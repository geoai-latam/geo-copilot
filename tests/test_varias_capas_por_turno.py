"""Varias capas vectoriales en UN turno ReAct: todas llegan al usuario, en orden, y la última es la activa.

Navegador con Terrnova (2026-11-29): el agente añadió cinco capas en un turno (límite de La Calera,
páramos, áreas protegidas, títulos mineros, ficha), su texto habló de todas, pero la respuesta
llevó UNA («1 resultados · capa»): `result_layer_ref` es un slot y cada paso pisaba al anterior.
Integración: el bucle real (ScriptedLLM) con la materialización MCP real sobre un workspace falso,
y la salida real de /query (`turno_salida._artefactos` → `construir_artefactos`).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from geo_copilot.core.scripted_llm import ScriptedLLM, tool_call_response
from geo_copilot.orchestrator.nodes import agent_loop
from geo_copilot.orchestrator.nodes.bucle_react import apartar_capa_previa
from geo_copilot.platform.artefactos import capas_previas_unicas
from geo_copilot.platform.contracts import ArtifactBundle

#: (título que elige el LLM, elementos) de cada herramienta del turno
_CAPAS = {"lugares__lugares_limite": ("La Calera, Cundinamarca", 1),
          "tn_ambiente__minambiente_paramos_en_zona": ("Páramos en La Calera", 5),
          "tn_territorio__anm_titulos_en_zona": ("Títulos mineros vigentes en La Calera", 3)}


def _fc(n: int) -> dict:
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.9 + i / 100, 4.7]},
         "properties": {"i": i}} for i in range(n)]}


class _Workspace:
    """Lo mínimo del DatasetStore: guarda cada capa con su id y la devuelve como GeoJSON."""

    def __init__(self) -> None:
        self.capas: dict[str, dict] = {}

    async def ingest_features(self, sesion, nombre, fc, *, provenance, **_):
        ds = f"ds_{len(self.capas):016x}"
        self.capas[ds] = fc
        ref = {"id": ds, "name": nombre, "kind": "vector", "provider": "mcp:x", "crs": "EPSG:4326",
               "storage": {"kind": "workspace-table", "schema_name": "ws_s", "table": f"d_{ds[3:]}"},
               "provenance": provenance.model_dump(mode="json"), "feature_count": len(fc["features"])}
        return SimpleNamespace(model_dump=lambda mode=None: ref)

    async def to_geojson(self, sesion, ds, *, limit=10_000, **_):
        return self.capas[ds]


async def _turno_con_tres_capas(ws: _Workspace, *ordenes: dict) -> dict:
    """El turno: las tres capas, luego las `ordenes` al mapa (map_command real), luego `answer`."""
    from geo_copilot.orchestrator.capabilities_mapa import _map_command
    from geo_copilot.platform.mcp import materializar as m

    cfg = SimpleNamespace(id="x", tiles=SimpleNamespace(prefixes=[]), trust="trusted")

    async def dispatch(graph, working, name, args):
        if name == "map_command":
            return await _map_command(graph, working, args)
        titulo, n = _CAPAS[name]
        gr = {"geo_result": "1", "facts": {"elementos": n},
              "artifacts": [{"kind": "feature_collection", "name": "x", "crs": "EPSG:4326", "data": _fc(n)}]}
        return await m._materializar(cfg, name, gr, working, args, titulo=titulo)

    script = [tool_call_response(n, {}, call_id=f"c{i}") for i, n in enumerate(_CAPAS)]
    script += [tool_call_response("map_command", o, call_id=f"o{i}") for i, o in enumerate(ordenes)]
    script.append(tool_call_response("answer", {"text": "Te dejé el límite, los páramos y los títulos."},
                                     call_id="fin"))
    graph = SimpleNamespace(llm=ScriptedLLM(script))
    ajustes = SimpleNamespace(react_max_tool_calls=8, react_token_budget=0, react_max_reflections=0)
    with patch("geo_copilot.platform.workspace.context.store_actual", lambda: ws), \
         patch.object(agent_loop, "dispatch_tool", dispatch), \
         patch.object(agent_loop, "get_settings", return_value=ajustes):
        return await agent_loop.run(graph, {"query": "restricciones en La Calera", "session_id": "s"})


async def _artefactos_de_la_respuesta(result: dict, ws: _Workspace) -> list:
    from geo_copilot.api.routes import turno_salida

    t = SimpleNamespace(map_context_dict=None, active_layer_id=None, session_id="s")
    with patch("geo_copilot.api.dependencies.get_app_state", lambda: SimpleNamespace(dataset_store=ws)):
        arts, _, _ = await turno_salida._artefactos(result, t, layer_ref=result.get("result_layer_ref"),
                                                    tiles=None, results_data=None, row_count=0)
    return arts


@pytest.mark.asyncio
async def test_tres_capas_en_un_turno_llegan_las_tres_en_orden_y_la_ultima_es_la_activa():
    ws = _Workspace()
    result = await _turno_con_tres_capas(ws)
    arts = await _artefactos_de_la_respuesta(result, ws)

    capas = [a for a in arts if a.kind == "layer"]
    assert [c.layer.name for c in capas] == [t for t, _ in _CAPAS.values()]
    assert len({c.layer.id for c in capas}) == 3  # sin duplicados
    assert capas[-1].layer.id == result["result_layer_ref"]["id"]  # la activa: la última
    # cada una se puede dibujar (el cliente descarta una capa sin inline ni teselas)
    assert [len(c.inline["features"]) for c in capas] == [1, 5, 3]
    # «9 resultados · 3 capas»: el chat suma los elementos de las capas (ChatDock.resumenDeArtefactos)
    assert sum(c.layer.feature_count for c in capas) == 9
    ArtifactBundle(artifacts=arts)  # cumple el contrato


def test_una_capa_que_vuelve_a_ser_resultado_va_una_vez_en_su_ultimo_lugar():
    a, b, c = ({"layer_ref": {"id": f"ds_{x}"}} for x in "abc")
    assert [p["layer_ref"]["id"] for p in capas_previas_unicas([a, b, a, c], {"id": "ds_c"})] == ["ds_b", "ds_a"]
    assert capas_previas_unicas(None, None) == []


def test_la_capa_previa_lleva_su_estilo_solo_si_era_el_del_resultado():
    working = {"result_layer_ref": {"id": "ds_a"}, "symbology": {"layer_title": "Contorno"}}
    apartar_capa_previa(working, {"result_layer_ref": {"id": "ds_b"}})
    assert working["capas_previas"] == [{"layer_ref": {"id": "ds_a"}, "symbology": {"layer_title": "Contorno"}}]
    # un re-estilo de OTRA capa del mapa no es el estilo de la capa del turno
    otro = {"result_layer_ref": {"id": "ds_a"}, "symbology": {"x": 1}, "target_layer_id": "layer-3"}
    apartar_capa_previa(otro, {"result_layer_ref": None})
    assert otro["capas_previas"] == [{"layer_ref": {"id": "ds_a"}, "symbology": None}]
    # el mismo dataset (o un paso que no toca la capa) no se aparta
    igual = {"result_layer_ref": {"id": "ds_a"}}
    apartar_capa_previa(igual, {"result_layer_ref": {"id": "ds_a"}})
    apartar_capa_previa(igual, {"data": {"results": []}})
    assert "capas_previas" not in igual


@pytest.mark.asyncio
async def test_una_orden_al_mapa_sobre_una_capa_anterior_del_turno_se_acepta_y_lleva_su_dataset():
    """Navegador con Terrnova (2026-11-29): geocodificó la dirección (la PRIMERA capa del turno), trajo
    cuatro capas más y «zoom_to» sobre el punto falló: «la capa [ds_…] no está en el mapa». El
    frontend encuadró la última (la amenaza que cubre medio Bogotá) y el inmueble se perdió."""
    ws = _Workspace()
    primera = "ds_0000000000000000"  # el id que el workspace da a la primera capa del turno
    result = await _turno_con_tres_capas(ws, {"op": "zoom_to", "layer_id": primera, "args": {}})
    assert result["map_commands"] == [{"op": "zoom_to", "layer_id": primera, "args": {"bbox": None},
                                       "reason": None}]
    arts = await _artefactos_de_la_respuesta(result, ws)
    capas = [a.layer.id for a in arts if a.kind == "layer"]
    ordenes = [a.command for a in arts if a.kind == "map_command"]
    assert capas[0] == primera and capas[-1] == result["result_layer_ref"]["id"]
    assert [(o.op, o.layer_id) for o in ordenes] == [("zoom_to", primera)]
    # las capas van antes que la orden: el cliente ya tiene la del punto cuando la encuadra
    assert arts.index(next(a for a in arts if a.kind == "map_command")) > len(capas) - 1


@pytest.mark.asyncio
async def test_la_orden_sobre_una_capa_que_no_es_del_turno_ni_del_mapa_sigue_rechazandose():
    from geo_copilot.orchestrator.capabilities_mapa import _map_command

    working = {"capas_previas": [{"layer_ref": {"id": "ds_aaaaaaaaaaaaaaaa", "name": "Dirección"}}],
               "result_layer_ref": {"id": "ds_bbbbbbbbbbbbbbbb"}}
    ok = await _map_command(None, dict(working), {"op": "set_opacity", "layer_id": "[ds_aaaaaaaaaaaaaaaa]",
                                                  "args": {"opacity": 0.5}})
    assert ok.success and "«Dirección»" in ok.observation
    assert ok.delta["map_commands"][0]["layer_id"] == "ds_aaaaaaaaaaaaaaaa"
    mal = await _map_command(None, dict(working), {"op": "zoom_to", "layer_id": "ds_cccccccccccccccc"})
    assert not mal.success and "«Dirección» (de este turno)" in mal.observation
