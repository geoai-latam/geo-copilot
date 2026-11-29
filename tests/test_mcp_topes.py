"""Los topes que declara Terrnova (`max_vertices`, `max_lado_grados`, el ancho del corredor) se aplican
ANTES de llamar: si lo que se enviaría no cabe, no se llama (no se cobra) y el LLM recibe las cifras.

Plan cliente Terrnova, PR 5 (2026-11-29): el límite de La Calera (3.834 vértices) y Bogotá (1,106° de
alto) se enviaban enteros y volvían como `zona_demasiado_grande`; una vía de INVÍAS en 62 tramos
contiguos se rechazaba sin unirlos. La herramienta es la REAL de `tools/list` (fixture, sin red),
traducida por `geo_de_servidor`; la llamada pasa por el `ejecutar_tool` real con un servidor falso.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp.config import McpConfig
from geo_copilot.platform.mcp.dialecto import ficha_de_fuente, geo_de_servidor
from geo_copilot.platform.mcp.ejecucion import ejecutar_tool
from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

FIXTURE = Path(__file__).with_name("fixtures") / "terrnova_tools_list.json"
TOOL = "pnn_areas_protegidas_en_poligono"
FUENTE = "pnn.runap"


@pytest.fixture(scope="module")
def catalogo() -> dict[str, dict]:
    return {t["name"]: t for t in json.loads(FIXTURE.read_text(encoding="utf-8"))}


def _estado(t: dict, servidor: str = "tn_ambiente") -> EstadoTool:
    meta = {**(t.get("_meta") or {}), "terranova": {"fuente": FUENTE}}  # la fixture recortada no la trae
    return EstadoTool(servidor, t["name"], f"{servidor}__{t['name']}", True, None, "read", "h",
                      geo_de_servidor(meta["geo"], t["inputSchema"]), esquema=t["inputSchema"],
                      **ficha_de_fuente(meta))


def _hub(catalogo: dict) -> tuple[McpHub, object, EstadoTool, list[dict]]:
    recibidos: list[dict] = []

    class Con:
        async def call_tool(self, tool, args):
            recibidos.append(args)
            return SimpleNamespace(content=[], isError=False,
                                   structuredContent={"contrato": "rt/1", "estado": "no_encontrado", "datos": {}})

    cfg = McpConfig.model_validate({"servers": [{"id": "tn_ambiente", "url": "http://x/mcp", "conformance": "G1",
                                                 "description": "Ambiente.", "auth": {"type": "none"},
                                                 "tools": {"allow": ["*"]}}]}).servers[0]
    hub = McpHub(McpConfig.model_validate({"servers": []}))
    hub.conexiones = {cfg.id: Con()}
    for nombre in (TOOL, "pnn_areas_protegidas_en_zona", "pnn_areas_protegidas_en_punto"):
        est = _estado(catalogo[nombre])
        hub.tools[est.nombre_llm] = est
    return hub, cfg, hub.tools[f"tn_ambiente__{TOOL}"], recibidos


def _capa(*geoms: dict) -> dict:
    return {"type": "FeatureCollection",
            "features": [{"type": "Feature", "properties": {}, "geometry": g} for g in geoms]}


def _working(fc: dict) -> dict:
    return {"session_id": "s", "map_layers": {"ds_1": {"data": fc}},
            "map_context": {"layers": [{"id": "ds_1", "name": "Zona"}]}}


def _circulo(n: int, radio: float = 0.05, cx: float = -73.9, cy: float = 4.75) -> dict:
    anillo = [[cx + radio * math.cos(2 * math.pi * i / n), cy + radio * math.sin(2 * math.pi * i / n)]
              for i in range(n)]
    return {"type": "Polygon", "coordinates": [anillo + [anillo[0]]]}


def _rectangulo(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def test_el_spec_trae_los_topes_y_la_ficha_la_fuente(catalogo):
    est = _estado(catalogo[TOOL])
    assert est.geo["inputs"]["poligono"]["max_vertices"] == 500
    assert est.geo["inputs"]["corredor"]["max_lado_grados"] == 1.0 and est.geo["inputs"]["corredor"]["ancho"] == "ancho_m"
    assert (est.fuente, est.entradas) == (FUENTE, ("poligono", "corredor"))
    assert ficha_de_fuente({"geo": {"inputs": {}}}) == {} and ficha_de_fuente(None) == {}


@pytest.mark.asyncio
async def test_una_capa_de_501_vertices_no_llama_y_dice_como_simplificarla(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(_capa(_circulo(500))), {"poligono": "ds_1"})
    assert recibidos == [] and out.success is False
    assert "Polygon de 501 vértices" in out.observation and "hasta 500" in out.observation
    assert 'ws_simplify(dataset="ds_1", max_vertices=500)' in out.observation
    assert "no se cobró" in out.observation


@pytest.mark.asyncio
async def test_bogota_a_1_1_grados_da_el_motivo_y_las_hermanas(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    bogota = _rectangulo(-74.45, 3.73, -73.99, 4.836)  # 1,106° sur-norte, como el límite real
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(_capa(bogota)), {"poligono": "ds_1"})
    assert recibidos == [] and out.success is False
    assert "1,106° sur-norte" in out.observation and "hasta 1,00° de lado" in out.observation
    assert "Simplificar no achica el lado" in out.observation
    assert "`tn_ambiente__pnn_areas_protegidas_en_zona` (entrada: bbox)" in out.observation
    assert "`tn_ambiente__pnn_areas_protegidas_en_punto` (entrada: punto)" in out.observation


@pytest.mark.asyncio
async def test_dos_features_que_unidas_caben_pasan(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    # 2 × 301 vértices por separado, pero se solapan del todo: la unión es una sola de 301
    fc = _capa(_circulo(300), _circulo(300))
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(fc), {"poligono": "ds_1"})
    assert len(recibidos) == 1 and recibidos[0]["poligono"]["type"] == "Polygon", out.observation
    assert "de lado" in out.observation  # la zona usada lleva el lado medido


@pytest.mark.asyncio
async def test_dos_tramos_contiguos_llegan_como_una_linea(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    fc = _capa({"type": "LineString", "coordinates": [[-73.9, 4.7], [-73.85, 4.72]]},
               {"type": "LineString", "coordinates": [[-73.85, 4.72], [-73.8, 4.75]]})
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(fc), {"corredor": "ds_1", "ancho_m": 1000})
    assert len(recibidos) == 1, out.observation
    assert recibidos[0]["corredor"]["type"] == "LineString" and len(recibidos[0]["corredor"]["coordinates"]) == 3


@pytest.mark.asyncio
async def test_un_corredor_de_2_vertices_con_ancho_1000_llega_como_linestring(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    linea = {"type": "LineString", "coordinates": [[-73.95, 4.7], [-73.9, 4.72]]}
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(_capa(linea)), {"corredor": "ds_1", "ancho_m": 1000})
    assert json.loads(json.dumps(recibidos[0]["corredor"])) == linea and recibidos[0]["ancho_m"] == 1000
    assert "LineString de 2 vértices" in out.observation and "500 m a cada lado" in out.observation


@pytest.mark.asyncio
async def test_el_lado_del_corredor_cuenta_su_ancho(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    linea = {"type": "LineString", "coordinates": [[-74.0, 4.7], [-73.005, 4.7]]}  # 0,995° sola
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(_capa(linea)), {"corredor": "ds_1", "ancho_m": 2000})
    assert recibidos == [], out.observation
    assert "1000 m a cada lado" in out.observation and "hasta 1,00° de lado" in out.observation


@pytest.mark.asyncio
async def test_tres_tramos_de_invias_dan_el_hecho_del_buffer(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    tramos = [{"type": "LineString", "coordinates": [[-74.0 + i * 0.1, 4.7], [-73.95 + i * 0.1, 4.7]]}
              for i in range(3)]
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(_capa(*tramos)), {"corredor": "ds_1", "ancho_m": 1000})
    assert recibidos == [] and out.success is False
    assert "MultiLineString de 3 tramos" in out.observation
    assert 'ws_buffer(dataset="ds_1", meters=500, dissolve=true)' in out.observation
    assert "`poligono`" in out.observation


@pytest.mark.asyncio
async def test_una_linea_en_poligono_nombra_el_corredor(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    linea = {"type": "LineString", "coordinates": [[-73.95, 4.7], [-73.9, 4.72]]}
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(_capa(linea)), {"poligono": "ds_1"})
    assert recibidos == [] and "`corredor` (con `ancho_m`)" in out.observation


@pytest.mark.asyncio
async def test_fuera_de_tope_no_pide_aprobacion_de_una_llamada_que_no_se_hara(catalogo):
    # tras leer un servicio no confiable, llamar a otro pide aprobación; si la zona no cabe, ni se pregunta
    hub, cfg, est, recibidos = _hub(catalogo)
    working = {**_working(_capa(_circulo(500))), "mcp_no_confiables_en_el_turno": ["otro"]}
    out = await ejecutar_tool(hub, cfg, TOOL, est, working, {"poligono": "ds_1"},
                              graph=SimpleNamespace(hitl_manager=None))
    assert recibidos == [] and "hasta 500" in out.observation and "aprobación" not in out.observation


@pytest.mark.asyncio
async def test_un_tramo_vacio_en_la_capa_no_rompe_la_union(catalogo):
    hub, cfg, est, recibidos = _hub(catalogo)
    linea = {"type": "LineString", "coordinates": [[-73.95, 4.7], [-73.9, 4.72]]}
    fc = _capa(linea, {"type": "LineString", "coordinates": []})
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(fc), {"corredor": "ds_1", "ancho_m": 1000})
    assert len(recibidos) == 1 and recibidos[0]["corredor"]["type"] == "LineString", out.observation
