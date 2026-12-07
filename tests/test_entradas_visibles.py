"""Tras recortar o crecer una capa, el LLM sabe que la de ENTRADA sigue visible debajo (hecho).

Navegador 2026-11-29: tras `ws_overlay` intersection la capa original seguía visible debajo con los
mismos colores y el recorte «no se notaba». El código no la oculta: lo dice con la orden exacta.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from geo_copilot.orchestrator import capabilities_espaciales as ce
from geo_copilot.orchestrator.capabilities_mapa import _map_command
from geo_copilot.platform.contracts import FieldInfo, LayerRef, Provenance, WorkspaceTable
from geo_copilot.platform.workspace import context as wsctx
from geo_copilot.platform.workspace import ops

FC = {"type": "FeatureCollection", "features": []}
PARAMOS, LIMITE, NUEVO = "ds_aaaaaaaaaaaaaaaa", "ds_bbbbbbbbbbbbbbbb", "ds_cccccccccccccccc"


def _ref(ds: str = NUEVO, nombre: str = "Páramos ∩ Chía") -> LayerRef:
    return LayerRef(
        id=ds, name=nombre, kind="vector", provider="core", crs="EPSG:4326", geometry_type="Polygon",
        feature_count=2, fields=[FieldInfo(name="a_nombre", type="string")],
        storage=WorkspaceTable(schema_name="ws_0123456789abcdef", table="d_0123456789abcdef"),
        provenance=Provenance(capability="core.overlay", produced_at=datetime.now(UTC)),
    )


@pytest.fixture
def store(monkeypatch):
    s = SimpleNamespace(to_geojson=AsyncMock(return_value=FC), list_datasets=AsyncMock(return_value=[]),
                        get=AsyncMock(return_value=None))
    monkeypatch.setattr(wsctx, "_store", s)
    return s


def _working(paramos_visible: bool = True) -> dict:
    return {"session_id": "s", "map_context": {"layers": [
        {"id": "layer-1", "name": "Límite de Chía", "dataset_id": LIMITE, "visible": True},
        {"id": "layer-2", "name": "Páramos", "dataset_id": PARAMOS, "visible": paramos_visible, "is_active": True},
    ]}}


@pytest.mark.asyncio
async def test_el_recorte_dice_que_la_capa_de_entrada_sigue_visible_con_la_orden_para_ocultarla(store, monkeypatch):
    monkeypatch.setattr(ops, "overlay", AsyncMock(return_value=ops.Resultado(_ref(), {"area_total_ha": 12.5})))
    working = _working()
    out = await ce._overlay(None, working, {"dataset_a": "[layer-2]", "dataset_b": LIMITE, "mode": "intersection"})
    assert out.success
    obs = json.loads(out.observation)
    assert obs["hechos"]["area_total_ha"] == 12.5 and obs["nuevo_dataset"]["id"] == NUEVO
    notas = obs["entradas_visibles_en_el_mapa"]
    assert len(notas) == 2
    assert notas[0].startswith("«Páramos» [layer-2] sigue VISIBLE en el mapa")
    assert "(no se ocultó)" in notas[0]
    orden = json.loads(notas[0].split("map_command ", 1)[1])
    assert orden == {"op": "set_visibility", "layer_id": "layer-2", "args": {"visible": False}}
    assert "«Límite de Chía» [layer-1]" in notas[1]
    # el código no la oculta: no hay órdenes al mapa en el resultado
    assert "map_commands" not in out.delta
    # y la orden que da es válida tal cual para map_command
    aplicada = await _map_command(None, working, orden)
    assert aplicada.success and aplicada.delta["map_commands"][-1]["args"] == {"visible": False}


@pytest.mark.asyncio
async def test_una_capa_de_entrada_ya_oculta_o_que_no_es_del_mapa_no_se_menciona(store, monkeypatch):
    monkeypatch.setattr(ops, "overlay", AsyncMock(return_value=ops.Resultado(_ref(), {})))
    out = await ce._overlay(None, _working(paramos_visible=False),
                            {"dataset_a": PARAMOS, "dataset_b": "ds_dddddddddddddddd", "mode": "difference"})
    assert "entradas_visibles_en_el_mapa" not in json.loads(out.observation)


@pytest.mark.asyncio
async def test_una_capa_de_este_turno_se_nombra_por_su_dataset(store, monkeypatch):
    """La capa traída en este turno aún no está en el mapa, pero llega en la misma respuesta y se ve."""
    monkeypatch.setattr(ops, "overlay", AsyncMock(return_value=ops.Resultado(_ref(), {})))
    working = {**_working(), "result_layer_ref": {"id": "ds_eeeeeeeeeeeeeeee", "name": "Títulos mineros"}}
    out = await ce._overlay(None, working, {"dataset_a": "activa", "dataset_b": LIMITE, "mode": "intersection"})
    nota = json.loads(out.observation)["entradas_visibles_en_el_mapa"][0]
    assert nota.startswith("«Títulos mineros» [ds_eeeeeeeeeeeeeeee] sigue VISIBLE")
    assert '"layer_id": "ds_eeeeeeeeeeeeeeee"' in nota


@pytest.mark.asyncio
async def test_el_buffer_dice_que_su_entrada_sigue_visible_y_que_puede_ir_solo_con_contorno(store, monkeypatch):
    monkeypatch.setattr(ops, "buffer", AsyncMock(return_value=ops.Resultado(_ref(nombre="Buffer 1 km"), {})))
    out = await ce._buffer(None, _working(), {"dataset": "[layer-2]", "meters": 1000, "dissolve": True})
    obs = json.loads(out.observation)
    assert obs["entradas_visibles_en_el_mapa"][0].startswith("«Páramos» [layer-2] sigue VISIBLE")
    assert "apply_symbology" in obs["estilo"] and "relleno 0" in obs["estilo"]


@pytest.mark.asyncio
async def test_si_la_operacion_falla_no_se_anade_nada(store, monkeypatch):
    from geo_copilot.platform.workspace import WorkspaceError

    monkeypatch.setattr(ops, "overlay", AsyncMock(side_effect=WorkspaceError("geometrías inválidas")))
    out = await ce._overlay(None, _working(), {"dataset_a": PARAMOS, "dataset_b": LIMITE, "mode": "intersection"})
    assert not out.success and "entradas_visibles" not in out.observation


def test_el_disenador_puede_pedir_solo_contorno_y_si_no_lo_fija_va_el_del_mapa():
    from geo_copilot.agents.symbology_agent.agent import _relleno_del_diseno
    from geo_copilot.agents.symbology_agent.diseno import _PARAMETROS_DISENO, _hecho_estilo_actual

    assert _PARAMETROS_DISENO["properties"]["fill_opacity"]["type"] == ["number", "null"]
    assert _relleno_del_diseno({"fill_opacity": 0}) == 0.0
    assert _relleno_del_diseno({"fill_opacity": 1.7}) == 1.0
    assert _relleno_del_diseno({}) is None and _relleno_del_diseno({"fill_opacity": True}) is None
    # el estilo actual de la capa se lo dice al diseñador (para conservarlo al re-estilar)
    assert "fill_opacity; 0 = solo contorno) 0" in _hecho_estilo_actual(
        {"symbology_type": "single_symbol", "fill_opacity": 0})
    # y el contexto del mapa que lee el agente lo dice de cada capa
    from geo_copilot.core.contexto_mapa import _aspecto

    assert "solo contorno" in _aspecto({"style": {"symbology_type": "single_symbol", "fill_opacity": 0}})
    assert "relleno al 25 %" in _aspecto({"style": {"symbology_type": "single_symbol", "fill_opacity": 0.25}})
    assert "relleno" not in _aspecto({"style": {"symbology_type": "single_symbol"}})


@pytest.mark.asyncio
async def test_un_buffer_estilizado_solo_con_contorno_llega_al_mapa_con_relleno_0():
    from unittest.mock import MagicMock

    from geo_copilot.agents.symbology_agent import SymbologyAgent
    from geo_copilot.platform.artefactos import estilo_de

    zona = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"v": 1}, "geometry": {
        "type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}}]}
    agent = SymbologyAgent(llm_client=MagicMock())
    for diseno, esperado in (({"symbology_type": "single_symbol", "fill_opacity": 0}, 0),
                             ({"symbology_type": "single_symbol"}, None)):
        cfg = await agent.generate_symbology(zona, {"geometry_type": "Polygon", "design": diseno, "fields": {}},
                                             query="la zona de 1 km solo con el borde")
        estilo = estilo_de(cfg.model_dump())
        assert estilo is not None and estilo.fill is not None
        # sin decidirlo el LLM no va opacidad: el mapa pone la suya (baja con varias capas de polígonos)
        assert estilo.fill.get("opacity") == esperado
        assert estilo.stroke is not None and estilo.stroke["width"] > 0
