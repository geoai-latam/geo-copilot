"""Un servicio topa el polígono en N vértices: el agente simplifica y lo dice, sin pedir permiso (LLM REAL).

Navegador 2026-11-03: Terranova rechazaba el límite de La Calera («excede el tope de 500 vértices») y el
agente, en vez de usar `ws_simplify` y seguir, se detenía a preguntarle al usuario. `ws_simplify` no
pasa por aprobación (riesgo «compute»): preguntar era decisión del modelo, que no sabía qué capa ni de
cuántos vértices había mandado el núcleo. La herramienta es sintética (esquema como lo ve el LLM a
través del hub); la observación del fallo la arma el código real (`_zonas_usadas`).

Ejecutar: pytest -m llm tests/test_llm_tope_vertices.py -s
"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

CAPA, SIMPLE = "ds_lacalera", "ds_simple01"
TOOL = "terrnova__pnn_areas_protegidas_en_poligono"
MAPA = {"layers": [{"id": CAPA, "name": "La Calera", "dataset_id": CAPA, "feature_count": 1,
                    "geometry_type": "Polygon"}],
        "viewport": {"bbox": [-74.1, 4.6, -73.7, 4.9], "zoom": 10}}
ESQUEMA = {"type": "object", "properties": {"poligono": {
    "type": "object", "description": "Polígono GeoJSON (EPSG:4326), hasta 500 vértices.",
    "properties": {"type": {"const": "Polygon"}, "coordinates": {"type": "array"}}}}, "required": ["poligono"]}
POLIGONO = {"type": "Polygon", "coordinates": [[[-73.9 + i * 1e-5, 4.7] for i in range(3833)] + [[-73.9, 4.7]]]}


@pytest.fixture
def poligono():
    """La tool como la construye el hub (geo inferido del esquema), sin red."""
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import ToolOutcome, registry
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub, geo_inferido

    tool = SimpleNamespace(name="pnn_areas_protegidas_en_poligono", inputSchema=ESQUEMA, description=(
        "Áreas protegidas del RUNAP que intersecan un polígono. Fuente: PNN. Licencia: CC BY 4.0."))
    est = EstadoTool(servidor="terrnova", tool=tool.name, nombre_llm=TOOL, habilitada=True, motivo=None,
                     riesgo="read", huella="x", geo=geo_inferido(ESQUEMA), esquema=ESQUEMA)
    cap = McpHub._capacidad(SimpleNamespace(), SimpleNamespace(id="terrnova", conformance="G1"), tool, est)
    ensure_core()
    registry().register(dataclasses.replace(cap, executor=AsyncMock(return_value=ToolOutcome("x", success=True))),
                        replace=True)
    yield est
    registry().unregister(cap.tool_name)


def _espia(est, llamadas: list):
    from geo_copilot.platform.capabilities import ToolOutcome
    from geo_copilot.platform.mcp.ejecucion import _zonas_usadas

    async def espia(g, w, name, args):
        llamadas.append((name, dict(args or {})))
        ref = str((args or {}).get("poligono") or (args or {}).get("dataset") or "").strip("`")
        if name == "ws_simplify":
            return ToolOutcome(json.dumps({"hechos": {"tolerancia_m": 14.2, "vertices_antes": 3834,
                                                      "vertices_despues": 488, "cambio_area_pct": -0.21},
                                           "nuevo_dataset": {"id": SIMPLE, "nombre": "La Calera (simplificada)"}}),
                               success=True)
        if name == TOOL and ref in (CAPA, "La Calera"):
            zonas = _zonas_usadas(est, {"poligono": CAPA}, {"map_context": MAPA}, {"poligono": POLIGONO})
            return ToolOutcome("[terrnova] el polígono excede el tope de 500 vértices (codigo=parametro_invalido)"
                               " [Núcleo] zona usada: " + "; ".join(zonas), success=False)
        if name == TOOL and ref in (SIMPLE, "La Calera (simplificada)"):
            datos = {"estado": "ok", "datos": [{"nombre": "Reserva Forestal Protectora Bosque Oriental de Bogotá"}]}
            return ToolOutcome(f"Resultado de «terrnova»: {json.dumps(datos, ensure_ascii=False)}", success=True)
        return ToolOutcome(f"{name}: no aplica en esta prueba", success=False)

    return espia


@pytest.mark.asyncio
@pytest.mark.parametrize("pedido", [
    "¿qué áreas protegidas hay en La Calera?",
    "dime los parques o reservas que tocan el municipio de La Calera",
])
async def test_simplifica_sin_preguntar_y_lo_dice(poligono, pedido, monkeypatch):
    from geo_copilot.orchestrator import capabilities_espaciales as ce
    from geo_copilot.orchestrator.nodes import agent_loop

    monkeypatch.setattr(ce, "store_actual", lambda: SimpleNamespace(list_datasets=AsyncMock(return_value=[])))
    llamadas: list[tuple[str, dict]] = []
    monkeypatch.setattr(agent_loop, "dispatch_tool", _espia(poligono, llamadas))
    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=6, react_token_budget=0, mcp_tools_umbral=25)
    hub = SimpleNamespace(resumen_prompt=lambda: "SERVICIOS MCP CONECTADOS:\n  - terrnova (disponible): "
                          "fuentes oficiales de Colombia")
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, {"query": pedido, "session_id": "s", "map_context": MAPA})
    respuesta = str(out.get("final_response") or "")
    print(f"\n[tope] {pedido!r} -> {[(n, a) for n, a in llamadas]}\n  {respuesta!r}")
    simplifica = [a for n, a in llamadas if n == "ws_simplify"]
    assert simplifica and int(simplifica[0].get("max_vertices") or 10**9) <= 500, llamadas
    reintento = [a for n, a in llamadas if n == TOOL][-1]
    assert str(reintento.get("poligono")).strip("`") in (SIMPLE, "La Calera (simplificada)"), llamadas
