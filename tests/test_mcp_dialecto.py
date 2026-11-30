"""El `_meta.geo` de Terrnova ({entrada, salida}) se traduce al del núcleo ({inputs, outputs}).

2026-11-28: Terrnova publicó `_meta.geo` en su dialecto; como no venía vacío, `geo_inferido` no
corría y el núcleo (que lee `inputs`) no encontraba ningún argumento geo: 0 de 485 herramientas con
la geometría puesta por el núcleo, y el LLM volvía a escribir el GeoJSON a mano.

La fixture es el `tools/list` REAL de las 8 familias (485 herramientas), recortado: de cada
argumento que no es geo queda solo su tipo. Sin red.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp.dialecto import geo_de_servidor
from geo_copilot.platform.mcp.ejecucion import TITULO_CAPA
from geo_copilot.platform.mcp.hub import EstadoTool, McpHub, geo_inferido
from geo_copilot.platform.mcp.referencias import _resolver_geo

FIXTURE = Path(__file__).with_name("fixtures") / "terrnova_tools_list.json"
GEO_DEL_NUCLEO = {"poligono", "corredor", "bbox"}


@pytest.fixture(scope="module")
def tools() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _tool(tools: list[dict], nombre: str) -> dict:
    return next(t for t in tools if t["name"] == nombre)


def _geo(t: dict) -> dict:
    return geo_de_servidor((t.get("_meta") or {}).get("geo") or {}, t["inputSchema"])


def _capacidad(t: dict):
    servidor = f"tn_{t['familia']}"
    tool = SimpleNamespace(name=t["name"], description=t.get("description") or t["name"],
                           inputSchema=t["inputSchema"], meta=t.get("_meta"), annotations=None)
    est = EstadoTool(servidor, t["name"], f"{servidor}__{t['name']}", True, None, "read", "h", _geo(t),
                     esquema=t["inputSchema"])
    cfg = SimpleNamespace(id=servidor, conformance="G1", description="", siempre_visible=False, adapter=None)
    return est, McpHub._capacidad(SimpleNamespace(org_id=None), cfg, tool, est)  # type: ignore[arg-type]


def test_la_fixture_es_el_catalogo_entero(tools):
    assert len(tools) == 485
    assert sum(1 for t in tools if "entrada" in ((t.get("_meta") or {}).get("geo") or {})) == 218


def test_ninguna_entrada_geo_queda_sin_su_input(tools):
    """Cada polígono, corredor y bbox declarado queda como argumento que pone el núcleo; punto y divipola no."""
    sin_input = []
    for t in tools:
        inputs = _geo(t).get("inputs") or {}
        for e in ((t.get("_meta") or {}).get("geo") or {}).get("entrada") or []:
            if e["tipo"] in GEO_DEL_NUCLEO and e["argumentos"][0] not in inputs:
                sin_input.append((t["name"], e["argumentos"]))
            if e["tipo"] in ("punto", "divipola"):
                assert not set(e["argumentos"]) & set(inputs), (t["name"], e)
    assert sin_input == []
    assert sum(1 for t in tools if _geo(t).get("inputs")) == 58


def test_salida_true_da_outputs_y_salida_false_no(tools):
    con_salida = [t for t in tools if ((t.get("_meta") or {}).get("geo") or {}).get("salida") is True]
    assert len(con_salida) == 143
    assert all(_geo(t)["outputs"] == ["feature_collection"] for t in con_salida)
    sin = [t for t in tools if ((t.get("_meta") or {}).get("geo") or {}).get("salida") is False]
    assert sin and all(_geo(t)["outputs"] == [] for t in sin)


def test_sin_meta_geo_se_deduce_del_esquema_como_antes(tools):
    for t in tools:
        if not (t.get("_meta") or {}).get("geo"):
            assert _geo(t) == geo_inferido(t["inputSchema"]), t["name"]


def test_el_dialecto_del_kit_pasa_igual():
    kit = {"inputs": {"aoi": {"accepts": ["geometry", "layer_ref"]}}, "outputs": ["raster_tiles"], "cost": "high"}
    assert geo_de_servidor(kit, {"type": "object", "properties": {"aoi": {"type": "object"}}}) is kit


def test_poligono_y_corredor_se_piden_como_referencia_y_conservan_el_texto_del_servidor(tools):
    t = _tool(tools, "pnn_areas_protegidas_en_poligono")
    est, cap = _capacidad(t)
    assert est.geo["inputs"] == {
        "poligono": {"accepts": ["geojson_geometry"], "types": ["Polygon"], "max_vertices": 500, "max_lado_grados": 1},
        # el tope del corredor no está en `_meta.geo`: sale de `x-terrnova-*` del esquema
        "corredor": {"accepts": ["geojson_geometry"], "types": ["LineString"], "max_vertices": 500,
                     "max_lado_grados": 1.0, "ancho": "ancho_m"},
    }
    props = cap.parameters["properties"]
    for arg in ("poligono", "corredor"):
        assert props[arg]["type"] == "string" and "Referencia a una capa" in props[arg]["description"]
        assert f"Lo que recibe el servicio (el núcleo lo arma desde la capa): {t['inputSchema']['properties'][arg]['description']}" in props[arg]["description"]
    assert "hasta 500 vértices en total y 1° de lado" in props["poligono"]["description"]
    assert "Va con `ancho_m`" in props["corredor"]["description"]
    assert props["ancho_m"] == t["inputSchema"]["properties"]["ancho_m"]  # un number, intacto
    assert "ancho TOTAL" in props["ancho_m"]["description"]
    assert TITULO_CAPA in props
    assert set(cap.geo_inputs) == {"poligono", "corredor"}


def test_una_herramienta_sin_capa_no_ofrece_titulo_capa(tools):
    _, cap = _capacidad(_tool(tools, "reps_sedes_municipio"))
    assert TITULO_CAPA not in cap.parameters["properties"]
    assert cap.geo_inputs == {}


@pytest.mark.asyncio
async def test_el_nucleo_pone_el_poligono_dibujado_y_la_linea(tools):
    est, _ = _capacidad(_tool(tools, "pnn_areas_protegidas_en_poligono"))
    anillo = [[-74.06, 4.86], [-74.05, 4.86], [-74.05, 4.87], [-74.06, 4.87], [-74.06, 4.86]]
    capa = lambda g: {"data": {"type": "FeatureCollection", "features": [  # noqa: E731
        {"type": "Feature", "properties": {}, "geometry": g}]}}
    working = {
        "map_layers": {"layer-2": capa({"type": "Polygon", "coordinates": [anillo]}),
                       "via": capa({"type": "LineString", "coordinates": anillo[:3]})},
        "map_context": {"layers": [
            {"id": "layer-2", "name": "Área 1", "origin": {"capability": "user.sketch"}},
            {"id": "via", "name": "Vía"}]},
    }
    args, problema = await _resolver_geo(est, working, {"poligono": "dibujo", "geometria": True})
    assert problema is None and json.loads(json.dumps(args["poligono"])) == {"type": "Polygon", "coordinates": [anillo]}
    args, problema = await _resolver_geo(est, working, {"corredor": "via", "ancho_m": 1000})
    assert problema is None and args["corredor"]["type"] == "LineString" and args["ancho_m"] == 1000


@pytest.mark.asyncio
async def test_la_evaluacion_del_hub_traduce_el_meta_geo(tools):
    """La ruta real del hub (`McpHub._evaluar`), no un EstadoTool armado a mano: si se vuelve a
    `meta_geo(tool) or geo_inferido(...)`, el `_meta.geo` de Terrnova deja otra vez 0 argumentos geo."""
    from geo_copilot.platform.mcp.config import McpConfig

    t = _tool(tools, "pnn_areas_protegidas_en_poligono")
    cfg = McpConfig.model_validate({"servers": [{"id": "tn_ambiente", "url": "https://x.invalid/mcp",
                                                 "conformance": "G2", "trust": "trusted",
                                                 "description": "Ambiente (prueba).", "tools": {"allow": ["*"]}}]}).servers[0]
    tool = SimpleNamespace(name=t["name"], description=t.get("description"), inputSchema=t["inputSchema"],
                           meta=t.get("_meta"), annotations=None)
    est, _ = await McpHub(McpConfig.model_validate({"servers": []}))._evaluar(cfg, tool)
    assert set(est.geo["inputs"]) == {"poligono", "corredor"}
    assert est.geo["outputs"] == ["feature_collection"]
