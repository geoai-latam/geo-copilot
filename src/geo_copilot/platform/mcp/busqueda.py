"""Selección de herramientas a escala (S3.7 / T3.9).

Con muchos servidores enchufados, listar todas las tools en cada turno degrada
al LLM (más tokens, más confusión entre tools parecidas). Por encima de un
umbral, el LLM ve las capacidades del núcleo + el resumen por servidor + la
herramienta `find_tools`, y ÉL decide qué buscar; esta búsqueda solo ORDENA
candidatas por su descripción. Las encontradas quedan activas el resto del turno.

v1 léxica (BM25 sobre nombre + descripción, con prefijos para la morfología
del español); la interfaz `buscar()` permite cambiarla por embeddings sin tocar
el bucle.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from geo_copilot.platform.capabilities import Capability, ToolOutcome, registry

#: Clave del estado de trabajo con las tools MCP activadas en este turno.
ACTIVADAS = "herramientas_activadas"

_VACIAS = frozenset(
    "de la el los las un una unos unas y o en con por para del al que se su sus es son "
    "the of and or to in on for with a an is are by from as this that".split()
)


def _tokens(texto: str) -> list[str]:
    sin_tildes = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    crudos = re.split(r"[^a-z0-9]+", sin_tildes.replace("_", " "))
    # prefijo de 5: «vegetación»/«vegetal», «imagen»/«imágenes» caen juntas
    return [t[:5] for t in crudos if len(t) >= 3 and t not in _VACIAS]


def es_mcp(cap: Capability) -> bool:
    return cap.provider.startswith("mcp:")


def buscar(consulta: str, candidatas: Iterable[Capability], *, limite: int = 6) -> list[Capability]:
    """Las `limite` tools cuyo nombre + descripción mejor casan con la consulta (BM25)."""
    docs = [(c, _tokens(f"{c.tool_name} {c.description}")) for c in candidatas]
    q = _tokens(consulta)
    if not docs or not q:
        return []
    n = len(docs)
    media = sum(len(t) for _, t in docs) / n
    df: Counter[str] = Counter()
    for _, toks in docs:
        df.update(set(toks))
    puntuadas = []
    for cap, toks in docs:
        tf = Counter(toks)
        s = 0.0
        for t in q:
            if not tf[t]:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(toks) / media))
        if s > 0:
            puntuadas.append((s, cap.tool_name, cap))
    puntuadas.sort(key=lambda x: (-x[0], x[1]))
    return [c for _, _, c in puntuadas[:limite]]


def hay_demasiadas(graph: Any, umbral: int) -> bool:
    # solo se evalúan las MCP: registry().available() pediría también la
    # disponibilidad de find_tools, que es esta misma función (recursión)
    return sum(1 for c in registry().all() if es_mcp(c) and c.available(graph)) > umbral


def seleccion(graph: Any, activadas: Iterable[str], umbral: int) -> list[Capability]:
    """Las capacidades que el LLM ve en este paso del bucle.

    Hasta `umbral` tools MCP: todas (como siempre). Por encima: núcleo +
    `find_tools` + las que el LLM ya activó en este turno.
    """
    caps = registry().available(graph)
    if sum(1 for c in caps if es_mcp(c)) <= umbral:
        return [c for c in caps if c.tool_name != "find_tools"]
    activas = con_hermanas_nombradas(caps, activadas)
    return [c for c in caps if not es_mcp(c) or c.tool_name in activas]


def con_hermanas_nombradas(caps: Iterable[Capability], activadas: Iterable[str]) -> set[str]:
    """Las activadas, las de servidores `siempre_visible` y las herramientas de SU MISMO servidor que
    la descripción de una de ellas nombra.

    Hecho del servidor, no regla por tema: `lugares_buscar` dice «pide su límite con
    `lugares_limite(ref)`». Por encima del umbral esa hermana quedaba sin activar y el agente,
    sin poder llamarla, repetía la búsqueda y daba el área aproximada (Chía 85,42 km² en vez de
    80,03: 0/6 con los servidores de Terrnova conectados, 6/6 sin ellos, 2026-11-02)."""
    mcp = [c for c in caps if es_mcp(c)]
    activas = set(activadas) | {c.tool_name for c in mcp if c.siempre_visible}
    por_servidor: dict[str, list[Capability]] = {}
    for c in mcp:
        por_servidor.setdefault(c.provider, []).append(c)
    for c in [c for c in mcp if c.tool_name in activas]:
        srv = c.provider.removeprefix("mcp:")
        for h in por_servidor[c.provider]:
            corto = h.tool_name.removeprefix(f"{srv}__")
            if h.tool_name not in activas and re.search(rf"\b{re.escape(corto)}\b", c.description or ""):
                activas.add(h.tool_name)
    return activas


def clave_equivalencia(c: Capability) -> tuple[str, str]:
    """La misma herramienta en servidores distintos: mismo nombre corto y misma descripción CRUDA del
    servidor. No el `blurb`: lleva «[servidor]» delante y nunca coincidía (plan del cliente de Terrnova,
    PR 2: «DIVIPOLA de Chía» activaba las 8 copias de `dane_divipola_buscar`, una por familia)."""
    corto = c.tool_name.removeprefix(f"{c.provider.removeprefix('mcp:')}__")
    return corto, " ".join((c.descripcion_cruda or c.blurb).split()).lower()


#: Tope por defecto (caracteres) de los NOMBRES del catálogo; el de producción es `mcp_catalogo_max_chars`.
CATALOGO_MAX = 6000


@dataclass
class _Servicio:
    id: str
    descripcion: str
    total: int
    visible: bool
    nombres: list[str] = field(default_factory=list)
    repetidas: int = 0
    mostrados: int = 0


def _servicios(mcp: list[Capability], activas: set[str]) -> list[_Servicio]:
    """Por servidor (orden alfabético): cuántas tiene y los nombres que aún no se ven, sin repetir la misma
    herramienta de otro servidor ya listado."""
    por_id: dict[str, _Servicio] = {}
    vistas: set[tuple[str, str]] = set()
    for c in sorted(mcp, key=lambda c: c.tool_name):
        srv = c.provider.removeprefix("mcp:")
        s = por_id.setdefault(srv, _Servicio(srv, c.servidor_descripcion, 0, c.siempre_visible))
        s.total += 1
        clave = clave_equivalencia(c)
        if c.siempre_visible or c.tool_name in activas:
            vistas.add(clave)
            continue
        if clave in vistas:
            s.repetidas += 1
            continue
        vistas.add(clave)
        s.nombres.append(clave[0])
    for s in por_id.values():
        s.nombres = _intercalados(s.nombres)
    return [por_id[k] for k in sorted(por_id)]


def _intercalados(nombres: list[str]) -> list[str]:
    """Una de cada fuente (lo que va antes del primer «_»: `igac_`, `uaecd_`, `pot_`…) y luego la siguiente
    de cada una. Así lo que cabe del tope muestra todas las fuentes del servidor y no solo las primeras del
    alfabeto (en territorio, `ani_` y `anm_` llenaban el cupo y el catastro de Bogotá no aparecía)."""
    grupos: dict[str, list[str]] = {}
    for n in nombres:
        grupos.setdefault(n.split("_", 1)[0], []).append(n)
    vueltas = max((len(g) for g in grupos.values()), default=0)
    return [g[i] for i in range(vueltas) for g in grupos.values() if i < len(g)]


def _repartir(servicios: list[_Servicio], tope: int) -> None:
    """Reparte el tope de caracteres entre servidores, del que menos ocupa al que más: cada uno toma a lo
    sumo su parte del resto y lo que no gasta pasa a los siguientes. Con el corte en orden alfabético,
    los servidores del final (territorio, con el catastro de Bogotá) se quedaban sin ningún nombre."""
    pendientes = sorted(servicios, key=lambda s: sum(len(n) + 2 for n in s.nombres))
    restante = tope
    for i, s in enumerate(pendientes):
        cupo, usado = restante // (len(pendientes) - i), 0
        for n in s.nombres:
            if usado + len(n) + 2 > cupo:
                break
            usado += len(n) + 2
            s.mostrados += 1
        restante -= usado


def _linea(s: _Servicio) -> str:
    cuantas = f"{s.total} herramienta{'s' if s.total != 1 else ''}"
    if s.visible:
        cuantas += ", ya entre tus herramientas"
    elif s.repetidas:
        cuantas += f"; {s.repetidas} iguales a las de otro servicio ya listado"
    linea = f"  - {s.id} ({cuantas})" + (f" — {s.descripcion}" if s.descripcion else "")
    if s.mostrados:
        linea += f" | sin activar: {', '.join(s.nombres[:s.mostrados])}"
    if faltan := len(s.nombres) - s.mostrados:
        linea += f" (+{faltan} más{' sin nombrar' if not s.mostrados else ''}: búscalas con find_tools `query`)"
    return linea


def catalogo(graph: Any, activadas: Iterable[str], umbral: int, *, tope: int = CATALOGO_MAX) -> str:
    """Cada servidor MCP con lo que contiene y cuántas herramientas tiene, y los NOMBRES de las que no se ven
    en este paso hasta `tope` caracteres (hecho: qué existe).

    Sin esto, por encima del umbral el LLM no sabía qué había y, con el lugar nombrado, pedía al usuario
    que lo marcara en el mapa en vez de buscar (test_llm_mcp_escala: 6/15). Ningún servidor desaparece:
    el que no cabe se nombra igual, con su conteo y la indicación de buscar."""
    caps = registry().available(graph)
    mcp = [c for c in caps if es_mcp(c)]
    if len(mcp) <= umbral:
        return ""
    servicios = _servicios(mcp, con_hermanas_nombradas(caps, activadas))
    _repartir(servicios, tope)
    return ("CATÁLOGO DE LOS SERVICIOS CONECTADOS (cada uno con lo que contiene según su administrador y "
            "cuántas herramientas tiene; los nombres son de las que aún no están activas, sin el prefijo: el "
            "nombre completo es `<servicio>__<herramienta>`; actívalas con find_tools `names` o búscalas con "
            "`query`):\n" + "\n".join(_linea(s) for s in servicios))


def sin_equivalentes(caps: Iterable[Capability], limite: int) -> tuple[list[Capability], dict[str, list[str]]]:
    """Las primeras `limite` herramientas DISTINTAS y, de cada una, las equivalentes de otros servidores."""
    elegidas: list[Capability] = []
    duenas: dict[tuple[str, str], str] = {}
    otras: dict[str, list[str]] = {}
    for c in caps:
        clave = clave_equivalencia(c)
        if clave in duenas:
            otras[duenas[clave]].append(c.tool_name)
        elif len(elegidas) < limite:
            duenas[clave] = c.tool_name
            otras[c.tool_name] = []
            elegidas.append(c)
    return elegidas, {k: v for k, v in otras.items() if v}


def preseleccion(graph: Any, consulta: str, umbral: int, *, k: int = 8) -> list[str]:
    """Plan de fiabilidad F5 (patrón RAG-MCP): al empezar el turno, las `k` herramientas MCP que mejor
    casan con la consulta, por su nombre y su descripción, quedan activas con su esquema. Así el agente
    no depende de adivinar nombres de un catálogo largo. Las equivalentes (misma herramienta en varios
    servidores) cuentan una vez. Hasta el umbral no hace falta: el LLM ya las ve todas."""
    if k <= 0 or not consulta.strip() or not hay_demasiadas(graph, umbral):
        return []
    # las siempre visibles ya se ven: no ocupan los `k` cupos
    mcp = [c for c in registry().available(graph) if es_mcp(c) and not c.siempre_visible]
    elegidas, _ = sin_equivalentes(buscar(consulta, mcp, limite=len(mcp)), k)
    return [c.tool_name for c in elegidas]


def _limite_find_tools(args: dict) -> tuple[int, str]:
    """Cuántas activa find_tools por `query` (de settings) y, si se recortó lo pedido, el aviso."""
    from geo_copilot.core.config import get_settings

    ajustes = get_settings()
    maximo = ajustes.mcp_find_tools_max
    try:
        pedido = int(args.get("limit") or ajustes.mcp_find_tools_limite)
    except (TypeError, ValueError):
        pedido = ajustes.mcp_find_tools_limite
    limite = max(1, min(pedido, maximo))
    return limite, (f"\n(pediste {pedido}; el máximo por búsqueda es {maximo})" if pedido > maximo else "")


def _por_nombres(mcp: list[Capability], nombres: list[str]) -> tuple[list[Capability], list[str]]:
    por_nombre = {c.tool_name: c for c in mcp}
    por_corto: dict[str, Capability] = {}
    for c in mcp:
        por_corto.setdefault(c.tool_name.split("__", 1)[-1], c)
    halladas = [por_nombre.get(n) or por_corto[n] for n in nombres if n in por_nombre or n in por_corto]
    halladas = list({c.tool_name: c for c in halladas}.values())  # el mismo nombre dos veces cuenta una
    return halladas, [n for n in nombres if n not in por_nombre and n not in por_corto]


async def ejecutar_find_tools(graph: Any, working: dict, args: dict) -> ToolOutcome:
    consulta = str(args.get("query") or "").strip()
    nombres = [str(n).strip() for n in (args.get("names") or []) if str(n).strip()]
    if not consulta and not nombres:
        return ToolOutcome("find_tools necesita `names` (del catálogo) o `query` (qué quieres hacer).",
                           success=False)
    limite, recorte = _limite_find_tools(args)
    mcp = [c for c in registry().available(graph) if es_mcp(c)]
    halladas, desconocidas = _por_nombres(mcp, nombres)
    buscadas: list[Capability] = []
    if consulta:
        buscadas += buscar(consulta, mcp, limite=len(mcp))
    if desconocidas:
        # Plan de fiabilidad F5: un nombre que no existe (el de un servidor, uno mal escrito) se busca por
        # sus palabras en vez de rendirse: «No pude activar el servicio por su nombre exacto» cerraba la
        # respuesta sin consultar nada.
        buscadas += buscar(" ".join(desconocidas).replace("__", " "), mcp, limite=len(mcp))
    # Hecho: la misma herramienta en varios servidores. Con 6 servidores con la misma «clima», el LLM
    # llamaba a las 6 con la misma pregunta (test_llm_mcp_escala) y agotaba el presupuesto del turno; y
    # las copias llenaban los cupos y dejaban fuera a las distintas.
    # Las pedidas por nombre se activan todas (la otra copia, cuando la primera falló).
    # una herramienta hallada por `query` y por un nombre desconocido es la misma, no su equivalente
    buscadas = list({c.tool_name: c for c in buscadas}.values())
    pedidas = {clave_equivalencia(c) for c in halladas}
    otras, iguales = sin_equivalentes(
        [c for c in buscadas if c not in halladas and clave_equivalencia(c) not in pedidas], limite)
    distintas = [*halladas, *otras]
    if not distintas:
        return ToolOutcome(f"Ninguna herramienta de los servicios conectados casa con «{consulta or nombres}». "
                           "Prueba con otras palabras o responde con lo que tienes.", success=True)
    return _activadas(working, distintas, iguales, desconocidas, recorte)


def _activadas(working: dict, distintas: list[Capability], iguales: dict[str, list[str]],
               desconocidas: list[str], recorte: str) -> ToolOutcome:
    ya = list(working.get(ACTIVADAS) or [])
    nuevas = ya + [c.tool_name for c in distintas if c.tool_name not in ya]
    lineas = "\n".join(f"- {c.tool_name}: {c.blurb}" for c in distintas)
    if desconocidas:
        lineas += f"\n(no existen: {', '.join(desconocidas)}; se activaron las más parecidas por sus palabras)"
    for nombre, otras in iguales.items():
        lineas += (f"\n(equivalentes, la misma herramienta en otros servicios: {nombre} = {', '.join(otras)} — se "
                   "activó una y con ella basta; otra solo si esa falla, activándola con find_tools `names`)")
    # gpt-5.4 (2026-10-05): tras activar «elevación» respondía la altura de Monserrate de memoria («suele
    # citarse 3.150 m»). Que existan es el hecho; lo que miden ya no se responde sin llamarlas.
    return ToolOutcome(f"Herramientas activadas para este turno (ya puedes llamarlas):\n{lineas}{recorte}\n"
                       "Lo que una de ellas mide o consulta se responde LLAMÁNDOLA, no de memoria. Un lugar "
                       "NOMBRADO («el centro de Bogotá», «el cerro de Monserrate») ya es el dónde: si la "
                       "herramienta pide coordenadas, geocodifícalo (activa el geocodificador con find_tools si "
                       "no está) en vez de pedirle al usuario un punto exacto.",
                       success=True, delta={ACTIVADAS: nuevas})
