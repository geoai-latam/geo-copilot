"""La capa que devuelve un servicio con la zona que puso el núcleo: si se sale de esa zona, el LLM lo
sabe (cuánto y de qué); si cabe, no se dice nada.

Navegador 2026-11-29 (gpt-5.4, Terrnova de producción): «la capacidad de uso del IGAC recortada al
límite DANE de Chía». Terrnova devolvió las 34 unidades ENTERAS que tocan el polígono (se salen
kilómetros) y el agente respondió «ya dejé la capacidad de uso recortada a Chía». La herramienta de la
integración es la REAL de `tools/list` (fixture, sin red), con un Terrnova falso y el `ejecutar_tool` real.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp.config import McpConfig
from geo_copilot.platform.mcp.dialecto import geo_de_servidor
from geo_copilot.platform.mcp.ejecucion import ejecutar_tool
from geo_copilot.platform.mcp.fuera_de_zona import Zona, medir, texto
from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

FIXTURE = Path(__file__).with_name("fixtures") / "terrnova_tools_list.json"
TOOL = "igac_capacidad_uso_en_poligono"


def _rect(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _fc(*geoms: dict, props: dict | None = None) -> dict:
    return {"type": "FeatureCollection",
            "features": [{"type": "Feature", "properties": dict(props or {}), "geometry": g} for g in geoms]}


#: «Chía»: un cuadrado de 0,1° (≈ 11 km de lado) cerca de Chía, con un vértice en la mitad de cada lado:
#: el núcleo quita de la respuesta el ECO de lo que envió por su firma (tipo y vértices), y un rectángulo
#: de 5 vértices tendría la misma que las unidades de prueba.
CHIA = {"type": "Polygon", "coordinates": [[[-74.10, 4.82], [-74.05, 4.82], [-74.00, 4.82], [-74.00, 4.87],
                                            [-74.00, 4.92], [-74.05, 4.92], [-74.10, 4.92], [-74.10, 4.87],
                                            [-74.10, 4.82]]]}
ZONA = Zona("poligono", "ds_1", "la capa «Límite DANE de Chía»", CHIA)


# -- unitario -----------------------------------------------------------------------------------------


def test_una_capa_que_se_sale_dice_cuanto_de_su_area_y_cuantos_elementos():
    # una unidad dentro; otra que sale a la mitad hacia el este (0,1° × 0,05°: mitad fuera)
    dentro = _rect(-74.08, 4.84, -74.05, 4.87)
    mitad = _rect(-74.05, 4.88, -73.95, 4.93)  # 0,1 de ancho, solo -74.05..-74.00 dentro; y 4.92..4.93 fuera
    m = medir(_fc(dentro, mitad), ZONA)
    assert m is not None and m.dimension == 2 and (m.salen, m.total) == (1, 2)
    # mitad: 0,1×0,05 = 0,005 °²; dentro de ella: 0,05×0,04 = 0,002 → fuera 0,003; dentro: 0,0009
    assert m.fraccion == pytest.approx(0.003 / 0.0059, rel=0.01)
    t = texto(m, ZONA, "ds_res")
    assert t == ("las geometrías de esta capa NO están recortadas a la zona consultada: el 51 % de su área "
                 "(1 de 2 elementos) queda fuera de la capa «Límite DANE de Chía»; para dejar solo lo de "
                 'adentro: ws_overlay(dataset_a="ds_res", dataset_b="ds_1", mode="intersection")')


def test_la_zona_puede_ser_una_featurecollection():
    """El límite que da lugares-mcp es una FeatureCollection: `shape()` no la leía y la medida fallaba siempre."""
    zona_fc = Zona("aoi_geojson", "ds_1", "la capa «Límite de Chía»", _fc(CHIA, props={"nombre": "Chía"}))
    mitad = _rect(-74.05, 4.88, -73.95, 4.93)
    m = medir(_fc(_rect(-74.08, 4.84, -74.05, 4.87), mitad), zona_fc)
    assert m is not None and (m.salen, m.total) == (1, 2)
    assert m.fraccion == pytest.approx(medir(_fc(_rect(-74.08, 4.84, -74.05, 4.87), mitad), ZONA).fraccion)
    feature = Zona("aoi_geojson", "ds_1", "x", {"type": "Feature", "properties": {}, "geometry": CHIA})
    assert medir(_fc(mitad), feature).salen == 1


def test_una_capa_que_cabe_mide_cero():
    m = medir(_fc(_rect(-74.09, 4.83, -74.01, 4.91), _rect(-74.10, 4.82, -74.00, 4.92)), ZONA)
    # la misma caja con otros vértices: en la proyección sus lados difieren en milímetros (ruido numérico)
    assert m is not None and m.fraccion < 1e-4 and m.salen == 0


def test_lo_que_sobresale_por_redondeo_no_cuenta_como_fuera():
    """Un borde corrido 10 m (coordenadas redondeadas, zona simplificada) queda bajo la tolerancia."""
    from geo_copilot.platform.mcp.fuera_de_zona import TOLERANCIA

    m = medir(_fc(_rect(-74.10, 4.82, -73.9999, 4.92)), ZONA)
    assert m is not None and 0 < m.fraccion < TOLERANCIA and m.salen == 0


def test_puntos_se_cuentan_y_un_bbox_escrito_no_sugiere_overlay():
    puntos = [{"type": "Point", "coordinates": c} for c in ([-74.05, 4.87], [-73.5, 4.87], [-74.05, 5.5])]
    zona = Zona("bbox", "", "el rectángulo pedido", [-74.10, 4.82, -74.00, 4.92])
    m = medir(_fc(*puntos), zona)
    assert m is not None and m.dimension == 0 and (m.salen, m.total) == (2, 3)
    t = texto(m, zona, "ds_res")
    assert t == ("esta capa trae elementos FUERA de la zona consultada: 2 de 3 elementos quedan fuera de el "
                 "rectángulo pedido") and "ws_overlay" not in t


def test_un_corredor_se_mide_con_su_ancho_y_una_linea_sin_ancho_no():
    eje = {"type": "LineString", "coordinates": [[-74.10, 4.87], [-74.00, 4.87]]}
    # una vía que sigue el eje y luego se aleja 0,1° hacia el norte: fuera, casi la mitad de su longitud
    via = {"type": "LineString", "coordinates": [[-74.10, 4.87], [-74.00, 4.87], [-74.00, 4.97]]}
    m = medir(_fc(via), Zona("corredor", "ds_2", "la capa «Vía»", eje, ancho_m=1000))
    assert m is not None and m.dimension == 1 and m.salen == 1
    assert m.fraccion == pytest.approx(0.5, abs=0.03)
    assert medir(_fc(via), Zona("corredor", "ds_2", "x", eje)) is None


# -- integración: materializar → observación, con la herramienta real y un Terrnova falso ---------------


class Store:
    """Workspace en memoria: guarda la colección y la devuelve tal cual."""

    def __init__(self) -> None:
        self.capas: dict[str, dict] = {}

    async def ingest_features(self, sesion, nombre, fc, **_):
        ds = f"ds_{len(self.capas):016d}"
        self.capas[ds] = fc
        ref = {"id": ds, "name": nombre, "feature_count": len(fc.get("features") or []),
               "geometry_type": "Polygon"}
        return SimpleNamespace(model_dump=lambda mode=None: ref)

    async def to_geojson(self, sesion, ds, limit=5000):
        return self.capas[ds]


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    monkeypatch.setattr("geo_copilot.platform.workspace.context.store_actual", lambda: s)
    return s


def _hub(unidades: list[dict]) -> tuple[McpHub, object, EstadoTool, list[dict]]:
    t = next(x for x in json.loads(FIXTURE.read_text(encoding="utf-8")) if x["name"] == TOOL)
    recibidos: list[dict] = []

    class Con:  # Terrnova falso: devuelve las unidades que se le dan, enteras, como hace el real
        async def call_tool(self, tool, args):
            recibidos.append(args)
            sobre = {"contrato": "rt/1", "estado": "encontrado",
                     "datos": {"elementos": [{"unidad": f"U{i}", "area_ha": 10.0} for i in range(len(unidades))]},
                     "procedencia": [{"cita": "IGAC, capacidad de uso de las tierras 1:100.000"}],
                     "geo_result": {"geo_result": "1", "facts": {}, "artifacts": [{
                         "kind": "feature_collection", "name": "IGAC: capacidad de uso", "crs": "EPSG:4326",
                         "data": _fc(*unidades)}]}}
            return SimpleNamespace(content=[], isError=False, structuredContent=sobre)

    cfg = McpConfig.model_validate({"servers": [{"id": "tn_territorio", "url": "http://x/mcp", "conformance": "G2",
                                                 "trust": "trusted", "description": "Territorio.",
                                                 "auth": {"type": "none"}, "tools": {"allow": ["*"]}}]}).servers[0]
    hub = McpHub(McpConfig.model_validate({"servers": []}))
    hub.conexiones = {cfg.id: Con()}
    est = EstadoTool(cfg.id, TOOL, f"{cfg.id}__{TOOL}", True, None, "read", "h",
                     geo_de_servidor(t["_meta"]["geo"], t["inputSchema"]), esquema=t["inputSchema"])
    return hub, cfg, est, recibidos


def _working() -> dict:
    return {"session_id": "s", "map_layers": {"ds_1": {"data": _fc(CHIA)}},
            "map_context": {"layers": [{"id": "ds_1", "name": "Límite DANE de Chía"}]}}


def _capas_de(obs: str) -> list[dict]:
    return json.loads(obs[obs.index("{"):obs.rindex("}") + 1])["capas"]


@pytest.mark.asyncio
async def test_la_capa_entera_que_devuelve_terrnova_llega_al_llm_como_no_recortada(store):
    # 3 unidades: una dentro, dos que se salen al este kilómetros (como las de Chía)
    unidades = [_rect(-74.08, 4.84, -74.05, 4.87), _rect(-74.02, 4.84, -73.90, 4.88),
                _rect(-74.03, 4.89, -73.95, 4.95)]
    hub, cfg, est, recibidos = _hub(unidades)
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(), {"poligono": "ds_1"})
    assert out.success and recibidos[0]["poligono"]["type"] == "Polygon", out.observation
    capa = _capas_de(out.observation)[0]
    ds = out.delta["result_layer_ref"]["id"]
    assert capa["fuera_de_la_zona"].startswith("las geometrías de esta capa NO están recortadas a la zona "
                                               "consultada: el ")
    assert ("% de su área (2 de 3 elementos) queda fuera de la capa «Límite DANE de Chía»; para dejar solo "
            f'lo de adentro: ws_overlay(dataset_a="{ds}", dataset_b="ds_1", mode="intersection")'
            ) in capa["fuera_de_la_zona"]
    # va dentro de «capas», lo primero: también lo ve el juez (que recorta por el final)
    from geo_copilot.orchestrator.nodes.bucle_react import OBS_JUEZ, hechos_para_el_juez

    assert "NO están recortadas" in hechos_para_el_juez(out.observation, OBS_JUEZ)
    assert "_fuera" not in json.dumps(out.delta, default=str)  # el estado del turno no se ensucia


@pytest.mark.asyncio
async def test_una_capa_que_cabe_en_el_poligono_no_dice_nada(store):
    hub, cfg, est, _ = _hub([_rect(-74.08, 4.84, -74.05, 4.87), _rect(-74.04, 4.85, -74.01, 4.90)])
    out = await ejecutar_tool(hub, cfg, TOOL, est, _working(), {"poligono": "ds_1"})
    assert out.success and "fuera_de_la_zona" not in _capas_de(out.observation)[0]
    assert "recortadas" not in out.observation


@pytest.mark.asyncio
async def test_si_el_llm_escribe_la_geometria_el_nucleo_no_la_mide(store):
    """Sin referencia no hay zona puesta por el núcleo (no sabe a qué capa se refería)."""
    hub, cfg, est, _ = _hub([_rect(-74.02, 4.84, -73.90, 4.88)])
    out = await ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"poligono": CHIA})
    assert out.success and "fuera_de_la_zona" not in out.observation
