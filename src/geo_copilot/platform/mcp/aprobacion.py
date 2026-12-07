"""Aprobación de herramientas MCP en bloque, con lo que cambió a la vista (PR 9, opción A).

El pinning (pins.py) deshabilita una tool NUEVA en un servidor ya dado de alta o una cuya huella
(descripción, esquema, anotaciones y `_meta.geo`) cambió. Antes se re-aprobaba de a una, a ciegas y
con una recarga completa del catálogo por clic; un despliegue de Terrnova que tocaba 17 esquemas
eran 17 clics y, con 490 herramientas, una espera por cada uno.

Aquí: qué cambió (`cambios_de`, con el diff contra la copia aprobada y los cambios geo marcados),
aprobar lo VISTO (`aprobar_en_bloque`: solo si las huellas siguen siendo las que el administrador
revisó; si no, `HuellasDistintas` → 409) con un solo refresco del servidor afectado, y la parte del
prompt que dice cuántas hay apagadas sin listar cientos de nombres (`lineas_pendientes`).

Transición de huella (`evaluar_pin`): un pin de antes del PR 9 (sha256 sin prefijo, sin `_meta.geo`)
cuya parte vieja coincide se re-fija EN SILENCIO con la huella v2 y la copia de lo aprobado (se
registra en el log y en `por`); si no coincide, la tool cambió de verdad y queda deshabilitada. Así el
primer arranque con la huella nueva no apaga las ~490 herramientas ya aprobadas.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from geo_copilot.core.logging import get_logger
from geo_copilot.platform.mcp.pins import HUELLA_V2, PinStore, doc_tool, huella_doc, huella_v1

if TYPE_CHECKING:
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

logger = get_logger(__name__)

NUEVA, CAMBIADA = "nueva", "cambiada"
#: Quién «aprobó» un pin re-fijado por la migración de huella (queda en el pin y en el log).
POR_MIGRACION = "migracion-huella-v2"
MOTIVO_NUEVA = "es nueva en este servidor: queda pendiente hasta que un administrador la apruebe"
MOTIVO_CAMBIADA = ("la descripción, el esquema o su `_meta.geo` cambió desde que se aprobó; queda "
                   "deshabilitada hasta que un administrador la re-apruebe")
_PARTES = {"d": "descripcion", "s": "esquema", "a": "anotaciones", "g": "geo"}
_MAX_VALOR = 2000  # un valor del diff más largo se recorta (una descripción entera cabe)
_NOMBRES_EN_PROMPT = 5


@dataclass
class EvalPin:
    habilitada: bool
    motivo: str | None
    huella: str
    doc: dict
    pin: str | None  # NUEVA | CAMBIADA | None (aprobada)
    migrado: bool = False


async def evaluar_pin(pins: PinStore, clave: str, tool: Any, *, servidor_conocido: bool) -> EvalPin:
    """Compara la huella actual con la fijada; fija la primera (TOFU) y migra las de antes del PR 9."""
    doc = doc_tool(tool)
    h = huella_doc(doc)
    fijado = await pins.get(clave)
    if fijado == h:
        return EvalPin(True, None, h, doc, None)
    if fijado is None and servidor_conocido:
        # el alta del servidor aprobó lo que ofrecía entonces, no lo que añada después
        logger.warning("[mcp] tool nueva %s → pendiente de aprobación", clave)
        return EvalPin(False, MOTIVO_NUEVA, h, doc, NUEVA)
    if fijado is None:
        await pins.set(clave, h, por="primer-uso", doc=doc)  # alta del servidor (trust on first use)
        return EvalPin(True, None, h, doc, None)
    if not fijado.startswith(HUELLA_V2) and fijado == huella_v1(tool):
        # pin de antes del PR 9 y lo que cubría no cambió: se re-fija con la huella v2 (incluye
        # `_meta.geo`, que la vieja no cubría: se acepta como en el alta) y queda la copia
        await pins.set(clave, h, por=POR_MIGRACION, doc=doc)
        return EvalPin(True, None, h, doc, None, migrado=True)
    logger.warning("[mcp] tool %s cambió (rug pull?) → deshabilitada", clave)
    return EvalPin(False, MOTIVO_CAMBIADA, h, doc, CAMBIADA)


# ---------------------------------------------------------------------------
# Qué cambió
# ---------------------------------------------------------------------------

_FALTA = object()


def _valor(v: Any) -> Any:
    if v is _FALTA:
        return None
    texto = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return v if len(texto) <= _MAX_VALOR else texto[:_MAX_VALOR] + " …"


def _rutas(a: Any, b: Any, ruta: str) -> list[tuple[str, Any, Any]]:
    """Las hojas que difieren entre dos JSON (los diccionarios se recorren; lo demás se compara entero)."""
    if isinstance(a, dict) and isinstance(b, dict):
        salida: list[tuple[str, Any, Any]] = []
        for k in sorted(set(a) | set(b), key=str):
            salida += _rutas(a.get(k, _FALTA), b.get(k, _FALTA), f"{ruta}.{k}" if ruta else str(k))
        return salida
    return [] if a == b else [(ruta, a, b)]


def diferencias(antes: dict, ahora: dict, args_geo: set[str] | frozenset[str] = frozenset()) -> list[dict]:
    """Diff de dos copias `{d,s,a,g}`. `geo` marca lo que cambia qué geometría sale hacia el servidor:
    `_meta.geo` entero y el esquema de los argumentos que reciben geometría."""
    salida = []
    for parte, nombre in _PARTES.items():
        for ruta, a, b in _rutas(antes.get(parte, _FALTA), ahora.get(parte, _FALTA), ""):
            segmentos = ruta.split(".")
            arg_geo = parte == "s" and len(segmentos) > 1 and segmentos[0] == "properties" and segmentos[1] in args_geo
            tipo = "añadido" if a is _FALTA else "quitado" if b is _FALTA else "cambiado"
            salida.append({"parte": nombre, "ruta": ruta, "tipo": tipo, "antes": _valor(a), "ahora": _valor(b),
                           "geo": parte == "g" or arg_geo})
    return salida


async def _registro(pins: PinStore, clave: str) -> dict | None:
    leer = getattr(pins, "get_doc", None)
    return await leer(clave) if leer is not None else None


async def _ficha(hub: McpHub, e: EstadoTool) -> dict[str, Any]:
    ficha: dict[str, Any] = {"tool": e.tool, "herramienta": e.nombre_llm, "tipo": e.pin, "huella": e.huella,
                             "riesgo": e.riesgo, "descripcion": _valor(e.descripcion), "cambios": [],
                             "geo": False, "sin_copia": False}
    if e.pin != CAMBIADA:
        return ficha
    reg = await _registro(hub.pins, f"{e.servidor}:{e.tool}") or {}
    antes = reg.get("doc")
    ficha.update(aprobada_por=reg.get("por"), aprobada_en=reg.get("en"))
    if not isinstance(antes, dict):
        # pin de antes del PR 9 que SÍ cambió: no hay copia de lo aprobado; se muestra lo actual
        ficha["sin_copia"] = True
        return ficha
    ficha["cambios"] = diferencias(antes, e.doc, set((e.geo or {}).get("inputs") or {}))
    ficha["geo"] = any(c["geo"] for c in ficha["cambios"])
    return ficha


async def cambios_de(hub: McpHub, servidor: str) -> dict[str, Any]:
    """Las herramientas de `servidor` pendientes por el pinning, con su diff y su huella actual."""
    pendientes = sorted((e for e in hub.tools.values() if e.servidor == servidor and e.pin), key=lambda e: e.tool)
    fichas = [await _ficha(hub, e) for e in pendientes]
    return {"server": servidor, "nuevas": sum(f["tipo"] == NUEVA for f in fichas),
            "cambiadas": sum(f["tipo"] == CAMBIADA for f in fichas),
            "con_cambios_geo": sum(f["geo"] for f in fichas), "tools": fichas}


# ---------------------------------------------------------------------------
# Aprobar lo visto
# ---------------------------------------------------------------------------


class HuellasDistintas(Exception):
    """Lo que el administrador revisó ya no es lo que el servidor ofrece (cambió entre ver y aprobar)."""

    def __init__(self, tools: list[str]) -> None:
        super().__init__(", ".join(tools))
        self.tools = tools


async def aprobar_en_bloque(hub: McpHub, servidor: str, huellas: dict[str, str], *, por: str) -> dict[str, Any]:
    """Fija las huellas VISTAS de `servidor` (todas o ninguna) y refresca solo ese servidor."""
    from geo_copilot.platform.mcp.hub import nombre_llm

    def actual(tool: str) -> EstadoTool | None:
        e = hub.tools.get(nombre_llm(servidor, tool))
        return e if e is not None and (e.servidor, e.tool) == (servidor, tool) else None

    distintas = sorted(t for t, h in huellas.items() if (e := actual(t)) is None or e.huella != h)
    if distintas:
        raise HuellasDistintas(distintas)
    ya = sorted(t for t in huellas if (e := actual(t)) is not None and not e.pin)
    for tool, h in huellas.items():
        e = actual(tool)
        if e is not None and e.pin:
            await hub.pins.set(f"{servidor}:{tool}", h, por=por, doc=e.doc)
    await hub.refrescar(solo=servidor)
    siguen = sorted(t for t in huellas if (e := actual(t)) is None or not e.habilitada)
    logger.info("[mcp] %s: %d herramienta(s) aprobadas en bloque por %s", servidor, len(huellas) - len(ya), por)
    return {"server": servidor, "aprobadas": sorted(set(huellas) - set(ya)), "ya_aprobadas": ya,
            "siguen_deshabilitadas": siguen}


# ---------------------------------------------------------------------------
# Lo que lee el LLM
# ---------------------------------------------------------------------------


def _nombres(tools: list[str]) -> str:
    resto = len(tools) - _NOMBRES_EN_PROMPT
    return ", ".join(sorted(tools)[:_NOMBRES_EN_PROMPT]) + (f" y {resto} más" if resto > 0 else "")


def lineas_pendientes(apagadas: list[EstadoTool]) -> list[str]:
    """Cuántas hay apagadas y por qué, con pocos nombres: con 490 el prompt no lleva 490 nombres."""
    nuevas = [e.tool for e in apagadas if e.pin == NUEVA]
    cambiadas = [e.tool for e in apagadas if e.pin == CAMBIADA]
    otras = [e.tool for e in apagadas if e.pin not in (NUEVA, CAMBIADA)]
    lineas = []
    if cambiadas:
        lineas.append(f"    ⚠ {len(cambiadas)} deshabilitada(s) ({_nombres(cambiadas)}): cambiaron desde que se "
                      "aprobaron; no se pueden usar hasta que un administrador las re-apruebe")
    if nuevas:
        lineas.append(f"    ⚠ {len(nuevas)} nueva(s) sin aprobar ({_nombres(nuevas)}): el servidor las añadió "
                      "después de su alta; no se pueden usar hasta que un administrador las apruebe")
    if otras:
        lineas.append(f"    ⚠ {len(otras)} deshabilitada(s) por otro motivo ({_nombres(otras)})")
    return lineas
