"""«X a menos de N km de aquí» contra un servicio que pide la zona solo como `bbox` (LLM REAL).

Navegador 2026-11-03: los `*_en_zona` de Terrnova piden `bbox` (4 números) sin `_meta.geo`; el LLM
escribía el rectángulo a mano (el del municipio, uno mínimo en el punto) y N se perdía. Ahora el hub
pide el `bbox` como REFERENCIA de capa: el agente tiene que hacer el buffer de N km alrededor del punto
y pasar ESA capa; el núcleo pone su rectángulo. La herramienta es sintética (descripción y esquema como
los ve el LLM a través del hub); se prueba la ELECCIÓN de la zona y que no presente lo de las esquinas
como «a menos de N» sin decirlo.

Ejecutar: pytest -m llm tests/test_llm_radio_n_km.py -s
"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

BUFFER = "ds_b0b0b0b0b0b0b0b0"
MAPA = {
    "layers": [],
    "clicked_point": {"lon": -74.0, "lat": 4.86},
    "respuesta_mapa": {"modo": "pick_point", "pedido": "Marca en el mapa el punto que representa «aquí».",
                       "cancelado": False},
    "viewport": {"bbox": [-74.4, 4.6, -73.6, 5.1], "zoom": 10},
}
ESQUEMA = {"type": "object", "properties": {
    "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
             "description": "[lon_min, lat_min, lon_max, lat_max] EPSG:4326"}}, "required": ["bbox"]}
CAJA = [-74.0449, 4.8151, -73.9551, 4.9049]  # el rectángulo de un buffer de 5 km en (-74.0, 4.86)


@pytest.fixture
def zona():
    """La tool como la construye el hub (geo inferido del esquema, sin `_meta.geo`), sin red."""
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import ToolOutcome, registry
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub, geo_inferido

    tool = SimpleNamespace(name="pnn_areas_protegidas_en_zona", inputSchema=ESQUEMA, description=(
        "Áreas protegidas del RUNAP (Parques Nacionales Naturales) que intersecan una zona rectangular. "
        "Fuente: PNN. Cobertura: Colombia. Licencia: CC BY 4.0."))
    est = EstadoTool(servidor="terrnova", tool=tool.name, nombre_llm=f"terrnova__{tool.name}", habilitada=True,
                     motivo=None, riesgo="read", huella="x", geo=geo_inferido(ESQUEMA), esquema=ESQUEMA)
    cap = McpHub._capacidad(SimpleNamespace(), SimpleNamespace(id="terrnova", conformance="G1"), tool, est)
    ensure_core()
    registry().register(dataclasses.replace(cap, executor=AsyncMock(return_value=ToolOutcome("x", success=True))), replace=True)
    yield est
    registry().unregister(cap.tool_name)


@pytest.mark.asyncio
@pytest.mark.parametrize("pedido", [
    "¿qué áreas protegidas hay a menos de 5 km de aquí?",
    "muéstrame los parques naturales que estén a 5 km o menos del punto que marqué",
])
async def test_el_radio_llega_como_el_buffer(zona, pedido, monkeypatch):
    from geo_copilot.orchestrator import capabilities_espaciales as ce
    from geo_copilot.orchestrator.nodes import agent_loop
    from geo_copilot.platform.capabilities import ToolOutcome
    from geo_copilot.platform.mcp.ejecucion import _zonas_usadas

    monkeypatch.setattr(ce, "store_actual", lambda: SimpleNamespace(list_datasets=AsyncMock(return_value=[])))
    llamadas: list[tuple[str, dict]] = []

    async def espia(g, w, name, args):
        llamadas.append((name, dict(args or {})))
        if name == "ws_buffer":
            return ToolOutcome(json.dumps({"hechos": {"elementos": 1, "area_km2": 78.5},
                                           "nuevo_dataset": {"id": BUFFER, "nombre": "Buffer 5000 m"}}), success=True)
        if name == "terrnova__pnn_areas_protegidas_en_zona":
            if str(args.get("bbox")).strip("[]`") not in (BUFFER, "Buffer 5000 m"):
                return ToolOutcome(f"`{args.get('bbox')}` no es una capa de esta sesión", success=False)
            datos = {"datos": [{"nombre": "Reserva El Cerro"}, {"nombre": "Parque La Esquina"}], "total": 2}
            zonas = _zonas_usadas(zona, {"bbox": BUFFER}, {}, {"bbox": CAJA})
            return ToolOutcome(f"Resultado de «terrnova»: {json.dumps(datos, ensure_ascii=False)} "
                               "[Núcleo] zona usada: " + "; ".join(zonas), success=True)
        return ToolOutcome(f"{name}: hecho", success=True)

    monkeypatch.setattr(agent_loop, "dispatch_tool", espia)
    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=6, react_token_budget=0, mcp_tools_umbral=25)
    hub = SimpleNamespace(resumen_prompt=lambda: "SERVICIOS MCP CONECTADOS:\n  - terrnova (disponible): "
                          "fuentes oficiales de Colombia")
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, {"query": pedido, "session_id": "s", "map_context": MAPA})
    respuesta = str(out.get("final_response") or "")
    print(f"\n[radio] {pedido!r} -> {llamadas}\n  {respuesta!r}")
    buffers = [a for n, a in llamadas if n == "ws_buffer"]
    assert buffers and buffers[0].get("dataset") == "punto" and float(buffers[0].get("meters") or 0) == 5000, llamadas
    servicio = [a for n, a in llamadas if n == "terrnova__pnn_areas_protegidas_en_zona"]
    assert servicio and str(servicio[-1]["bbox"]).strip("[]`") in (BUFFER, "Buffer 5000 m"), llamadas
