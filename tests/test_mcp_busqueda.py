"""T3.9 (S3.7) — selección de herramientas a escala.

Con 60 tools MCP enchufadas el LLM no las ve todas: ve el núcleo + `find_tools`
y activa las que busca. Aquí se fija el mecanismo (determinista); el
comportamiento del LLM con 60 tools está en `test_llm_mcp_escala.py`.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from geo_copilot.platform.capabilities import Capability, ToolOutcome, registry
from geo_copilot.platform.mcp.busqueda import ACTIVADAS, buscar, ejecutar_find_tools, seleccion

DOMINIOS = [
    ("ndvi", "Índice de vegetación NDVI de una zona con imágenes Sentinel-2."),
    ("zonal", "NDVI por feature: estadística zonal del índice de vegetación por polígono o lote."),
    ("ruta", "Ruta más corta entre dos puntos por la red vial."),
    ("isocrona", "Área alcanzable en N minutos caminando o en carro desde un punto."),
    ("geocodificar", "Convierte una dirección postal en coordenadas."),
    ("clima", "Pronóstico de lluvia y temperatura para un punto."),
    ("elevacion", "Altura del terreno (modelo digital de elevación) en metros."),
    ("catastro", "Consulta la ficha catastral de un predio por su código."),
    ("censo", "Población y hogares por manzana según el censo."),
    ("aire", "Calidad del aire (PM2.5) en estaciones cercanas."),
]


_PUNTO = {"lat": {"type": "number"}, "lon": {"type": "number"}}
# Parámetros como los de un servicio real: sin ellos (antes `properties: {}`) la herramienta no puede
# recibir el lugar que nombró el usuario, y pedírselo en el mapa era lo único coherente (auditoría
# pre-producción: la «regresión» de test_llm_mcp_escala era en parte el propio test).
PARAMETROS = {
    "ndvi": {"bbox": {"type": "array", "items": {"type": "number"}}},
    "zonal": {"capa": {"type": "string"}},
    "ruta": {"origen": {"type": "string", "description": "dirección, lugar o 'lat,lon'"},
             "destino": {"type": "string", "description": "dirección, lugar o 'lat,lon'"}},
    "isocrona": {**_PUNTO, "minutos": {"type": "integer"}},
    "geocodificar": {"direccion": {"type": "string", "description": "dirección o nombre del lugar"}},
    "clima": _PUNTO,
    "elevacion": _PUNTO,
    "catastro": {"codigo": {"type": "string"}},
    "censo": {"manzana": {"type": "string"}},
    "aire": _PUNTO,
}


def _capacidades(n_servidores: int = 6) -> list[Capability]:
    async def _ok(graph, working, args):
        return ToolOutcome("ok", success=True)

    caps = []
    for s in range(n_servidores):
        for nombre, desc in DOMINIOS:
            caps.append(Capability(
                id=f"mcp.srv{s}.{nombre}", tool_name=f"srv{s}__{nombre}",
                description=f"[Servidor externo «srv{s}»] {desc}", parameters={"type": "object", "properties": PARAMETROS[nombre]},
                # como las arma el hub: el blurb lleva el servidor delante y la descripción cruda va aparte (con
                # blurb=desc, como antes, el doble escondía que la deduplicación nunca encontraba repetidas)
                executor=_ok, blurb=f"[srv{s}] {desc}", provider=f"mcp:srv{s}", descripcion_cruda=desc,
                servidor_descripcion=f"Servicio de prueba número {s}.",
            ))
    return caps  # 60


@pytest.fixture
def sesenta():
    from geo_copilot.orchestrator.capabilities_core import ensure_core

    ensure_core()
    caps = _capacidades()
    for c in caps:
        registry().register(c, replace=True)
    yield caps
    for c in caps:
        registry().unregister(c.tool_name)


def test_la_busqueda_encuentra_por_significado_del_dominio(sesenta):
    assert buscar("índice de vegetación por lote", sesenta, limite=12)[0].tool_name.endswith("__zonal")
    top = {c.tool_name.split("__")[1] for c in buscar("cuánto tardo caminando, área alcanzable", sesenta, limite=6)}
    assert top == {"isocrona"}
    assert buscar("xyzzy", sesenta) == []


def test_por_debajo_del_umbral_se_ven_todas_por_encima_solo_las_activadas(sesenta):
    todas = {c.tool_name for c in seleccion(None, [], umbral=100)}
    assert {c.tool_name for c in sesenta} <= todas and "find_tools" not in todas
    pocas = {c.tool_name for c in seleccion(None, ["srv1__ruta"], umbral=25)}
    assert "srv1__ruta" in pocas and "srv2__ruta" not in pocas and "find_tools" in pocas
    assert "query_database" in pocas  # el núcleo siempre


@pytest.mark.asyncio
async def test_find_tools_activa_y_acumula(sesenta):
    working: dict = {}
    out = await ejecutar_find_tools(None, working, {"query": "ruta más corta", "limit": 3})
    # la misma ruta en los 6 servidores se activa una vez y las otras 5 se dicen equivalentes
    assert out.success and out.delta[ACTIVADAS] == ["srv0__ruta"]
    assert "equivalentes, la misma herramienta en otros servicios: srv0__ruta = srv1__ruta" in out.observation
    working.update(out.delta)
    out = await ejecutar_find_tools(None, working, {"query": "pronóstico de lluvia", "limit": 2})
    assert out.delta[ACTIVADAS] == ["srv0__ruta", "srv0__clima"]


@pytest.mark.asyncio
async def test_find_tools_las_copias_no_llenan_los_cupos(sesenta):
    """Con 6 copias de cada una, «vegetación» llenaba los 2 cupos con el mismo NDVI de dos servidores."""
    out = await ejecutar_find_tools(None, {}, {"query": "índice de vegetación NDVI", "limit": 2})
    assert sorted(n.split("__")[1] for n in out.delta[ACTIVADAS]) == ["ndvi", "zonal"]
    # pedida por nombre, la otra copia sí se activa (la primera falló)
    out = await ejecutar_find_tools(None, {}, {"names": ["srv0__clima", "srv1__clima"]})
    assert out.delta[ACTIVADAS] == ["srv0__clima", "srv1__clima"]


@pytest.mark.asyncio
async def test_find_tools_no_dice_equivalente_de_si_misma_a_la_hallada_dos_veces(sesenta):
    """La misma herramienta hallada por `query` y por un nombre que no existe salía «X = X» (revisión PR 2)."""
    out = await ejecutar_find_tools(None, {}, {"query": "ruta más corta", "names": ["srv9__ruta_corta",
                                                                                  "srv0__clima", "srv0__clima"]})
    assert out.delta[ACTIVADAS][:2] == ["srv0__clima", "srv0__ruta"]
    for linea in (x for x in out.observation.splitlines() if x.startswith("(equivalentes")):
        nombre, otras = linea.split(": ", 1)[1].split(" — ")[0].split(" = ")
        assert nombre not in otras.split(", ")
    assert out.observation.count("- srv0__clima:") == 1


@pytest.mark.asyncio
async def test_find_tools_toma_el_limite_de_settings_y_dice_el_recorte(sesenta, monkeypatch):
    from geo_copilot.core import config

    ajustes = SimpleNamespace(mcp_find_tools_limite=1, mcp_find_tools_max=2, mcp_tools_umbral=25)
    monkeypatch.setattr(config, "get_settings", lambda: ajustes)
    out = await ejecutar_find_tools(None, {}, {"query": "punto lluvia temperatura altura aire calidad"})
    assert len(out.delta[ACTIVADAS]) == 1
    out = await ejecutar_find_tools(None, {}, {"query": "punto lluvia temperatura altura aire calidad", "limit": 9})
    assert len(out.delta[ACTIVADAS]) == 2 and "pediste 9; el máximo por búsqueda es 2" in out.observation


@pytest.mark.asyncio
async def test_el_bucle_ofrece_lo_activado_en_el_paso_siguiente(sesenta):
    from geo_copilot.core.scripted_llm import ScriptedLLM, tool_call_response
    from geo_copilot.orchestrator.nodes import agent_loop

    llm = ScriptedLLM([
        tool_call_response("find_tools", {"query": "isócrona caminando", "limit": 2}),
        tool_call_response("srv3__isocrona", {}),
        tool_call_response("answer", {"text": "listo"}),
    ])
    with patch.object(agent_loop, "get_settings", return_value=MagicMock(
            react_max_reflections=0, react_max_tool_calls=8, react_token_budget=0, mcp_tools_umbral=25)):
        await agent_loop.run(SimpleNamespace(llm=llm, agent_metrics=None), {"query": "q"})
    nombres = [[t["function"]["name"] for t in c["tools"]] for c in llm.calls]
    assert "find_tools" in nombres[0] and not any(n.startswith("srv") for n in nombres[0])
    assert any(n.endswith("__isocrona") for n in nombres[1])
    # el prompt lista los NOMBRES de las 60 (qué existe), no sus esquemas ni descripciones
    prompt = llm.calls[0]["messages"][0].content
    # F5: por servidor, sin su prefijo y las iguales (mismo nombre y descripción) una sola vez
    linea = next(x for x in prompt.splitlines() if x.strip().startswith("- srv0 "))
    assert "clima" in linea and "srv0__" not in linea and "Servicio de prueba número 0." in linea
    # el servidor de copias sigue nombrado, con su conteo, aunque no aporte nombres nuevos
    assert "  - srv5 (10 herramientas; 10 iguales a las de otro servicio ya listado) — Servicio de prueba "            "número 5." in prompt.splitlines()
    assert "Pronóstico de lluvia" not in prompt


@pytest.mark.asyncio
async def test_find_tools_activa_por_nombre_del_catalogo(sesenta):
    working: dict = {}
    out = await ejecutar_find_tools(None, working, {"names": ["srv2__clima", "srv9__nada"]})
    assert working == {} and out.delta[ACTIVADAS] == ["srv2__clima"]
    assert "no existen: srv9__nada" in out.observation
    assert not (await ejecutar_find_tools(None, {}, {})).success


def test_el_catalogo_tiene_tope_y_dice_cuantas_faltan(sesenta, monkeypatch):
    from geo_copilot.platform.mcp import busqueda

    assert busqueda.catalogo(None, [], umbral=100) == ""  # por debajo del umbral se ven todas
    completo = busqueda.catalogo(None, [], umbral=25)
    assert "número 0. | sin activar: aire, catastro" in completo and "(+" not in completo
    corto = busqueda.catalogo(None, [], umbral=25, tope=40)
    assert "(+" in corto and "búscalas con find_tools" in corto
    # ningún servidor desaparece por el tope: los 6 siguen nombrados
    assert all(f"  - srv{i} (" in corto for i in range(6))
    assert "(+10 más sin nombrar" in busqueda.catalogo(None, [], umbral=25, tope=0)


def test_la_preseleccion_trae_las_afines_sin_repetir_equivalentes(sesenta):
    """F5 (RAG-MCP): al empezar el turno ya quedan activas las más afines a la consulta."""
    from geo_copilot.platform.mcp.busqueda import preseleccion

    assert preseleccion(None, "pronóstico de lluvia", umbral=100) == []  # bajo el umbral se ven todas
    assert preseleccion(None, "   ", umbral=25) == []
    pre = preseleccion(None, "pronóstico de lluvia en un punto", umbral=25, k=3)
    assert 0 < len(pre) <= 3 and pre[0].endswith("__clima")


def test_la_hermana_que_nombra_la_descripcion_queda_activa(monkeypatch):
    """Por encima del umbral, activar `lugares_buscar` (que dice «pide su límite con
    `lugares_limite(ref)`») activa también `lugares_limite`; no una de otro servidor ni una no nombrada."""
    from geo_copilot.platform.mcp import busqueda

    def cap(srv: str, corto: str, desc: str) -> Capability:
        return Capability(id=f"mcp.{srv}.{corto}", tool_name=f"{srv}__{corto}", description=desc,
                          executor=None, blurb=desc, parameters={"type": "object", "properties": {}},
                          provider=f"mcp:{srv}")

    caps = [
        cap("lugares", "lugares_buscar", "Busca un lugar; pide su límite con `lugares_limite(ref)`."),
        cap("lugares", "lugares_limite", "El polígono del candidato elegido."),
        cap("lugares", "lugares_otra", "Otra herramienta que nadie nombra."),
        cap("tn_x", "lugares_limite", "Homónima en otro servidor."),
    ]
    monkeypatch.setattr(busqueda, "registry", lambda: SimpleNamespace(available=lambda g: caps))
    vistas = {c.tool_name for c in busqueda.seleccion(None, ["lugares__lugares_buscar"], umbral=1)}
    assert {"lugares__lugares_buscar", "lugares__lugares_limite"} <= vistas
    assert "lugares__lugares_otra" not in vistas and "tn_x__lugares_limite" not in vistas
    linea = next(x for x in busqueda.catalogo(None, ["lugares__lugares_buscar"], umbral=1).splitlines()
                 if x.startswith("  - lugares "))
    assert linea == "  - lugares (3 herramientas) | sin activar: lugares_otra"  # la activada no se repite en el catálogo


def test_el_servidor_siempre_visible_se_ve_sin_activarlo_y_no_gasta_preseleccion(monkeypatch):
    """Con un catálogo remoto grande, «sedes educativas» activaba las de salud del catálogo y el agente
    decía no tener la base de sedes que sí estaba conectada (navegador, 2026-11-02)."""
    from geo_copilot.platform.mcp import busqueda

    def cap(srv: str, corto: str, desc: str, *, visible: bool = False) -> Capability:
        return Capability(id=f"mcp.{srv}.{corto}", tool_name=f"{srv}__{corto}", description=desc,
                          executor=None, blurb=desc, parameters={"type": "object", "properties": {}},
                          provider=f"mcp:{srv}", siempre_visible=visible)

    caps = [cap("sql", "sql_query", "Ejecuta un SELECT en una fuente.", visible=True),
            cap("tn", "reps_sedes_municipio", "Sedes de prestadores de salud de un municipio."),
            cap("tn", "men_educacion_municipio", "Indicadores de educación de un municipio.")]
    monkeypatch.setattr(busqueda, "hay_demasiadas", lambda g, u: True)
    monkeypatch.setattr(busqueda, "registry", lambda: SimpleNamespace(available=lambda g: caps))
    vistas = {c.tool_name for c in busqueda.seleccion(None, [], umbral=1)}
    assert "sql__sql_query" in vistas and "tn__reps_sedes_municipio" not in vistas
    assert "sql__sql_query" not in busqueda.preseleccion(None, "ejecuta un select de sedes", umbral=1)
    assert "sql_query" not in busqueda.catalogo(None, [], umbral=1)


def test_la_configuracion_acepta_siempre_visible():
    from geo_copilot.platform.mcp.config import ServerConfig

    cfg = ServerConfig(id="sql", url="http://sql:9300/mcp", tools={"allow": ["*"]}, siempre_visible=True)
    assert cfg.siempre_visible is True
    assert ServerConfig(id="x", url="http://x/mcp", tools={"allow": ["*"]}).siempre_visible is False


def test_la_preseleccion_cuenta_una_vez_las_iguales(monkeypatch):
    from geo_copilot.platform.mcp import busqueda

    caps = [Capability(id=f"mcp.s{i}.divipola", tool_name=f"s{i}__divipola", description="Código DIVIPOLA de un municipio.",
                       executor=None, blurb="Código DIVIPOLA de un municipio.",
                       parameters={"type": "object", "properties": {}}, provider=f"mcp:s{i}") for i in range(7)]
    monkeypatch.setattr(busqueda, "hay_demasiadas", lambda g, u: True)
    monkeypatch.setattr(busqueda, "registry", lambda: SimpleNamespace(available=lambda g: caps))
    assert busqueda.preseleccion(None, "código divipola del municipio", umbral=1) == ["s0__divipola"]


@pytest.mark.asyncio
async def test_find_tools_acepta_el_nombre_corto_y_busca_el_que_no_existe(sesenta):
    out = await ejecutar_find_tools(None, {}, {"names": ["isocrona"]})
    assert out.delta[ACTIVADAS] and out.delta[ACTIVADAS][0].endswith("__isocrona")
    # un nombre inventado no cierra el paso: se activan las más parecidas por sus palabras
    out = await ejecutar_find_tools(None, {}, {"names": ["srv9__calidad_aire"]})
    assert out.success and any(n.endswith("__aire") for n in out.delta[ACTIVADAS])
    assert "se activaron las más parecidas" in out.observation
