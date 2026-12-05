"""Con el `_meta.geo` de Terrnova, el LLM pasa una REFERENCIA y el núcleo pone el polígono (LLM REAL).

2026-11-28: el dialecto de Terrnova ({entrada, salida}) no se traducía, el LLM veía `poligono` como un
objeto GeoJSON y lo escribía a mano. Las herramientas son las REALES de `tools/list` (fixture recortada,
sin red), construidas como lo hace el hub (`geo_de_servidor` + `McpHub._capacidad`); la geometría la pone
el `_resolver_geo` real.

Ejecutar: pytest -m llm tests/test_llm_dialecto_terrnova.py -s
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

FIXTURE = Path(__file__).with_name("fixtures") / "terrnova_tools_list.json"
TOOLS = ("pnn_areas_protegidas_en_poligono", "pnn_areas_protegidas_en_zona", "pnn_areas_protegidas_en_punto")
TOOL = "tn_ambiente__pnn_areas_protegidas_en_poligono"
DIBUJO_DS = "ds_5e1c0a2b9d7f4e11"
ANILLO = [[-73.98, 4.62], [-73.95, 4.62], [-73.95, 4.65], [-73.98, 4.65], [-73.98, 4.62]]
MAPA = {
    "layers": [{"id": "layer-1", "name": "Área 1", "kind": "vector-geojson", "geometry_type": "Polygon",
                "feature_count": 1, "dataset_id": DIBUJO_DS, "fields": [], "visible": True, "is_active": True,
                "opacity": 1, "origin": {"capability": "user.sketch", "arguments": {"geometria": "Polygon"}}}],
    "acciones": [{"op": "add_layer", "layer_id": "layer-1", "layer_name": "Área 1", "args": {"dibujo": "Polygon"},
                  "at": "2026-11-29T10:00:00Z", "author": "user", "undone": False}],
}
WORKING = {"map_context": MAPA, "map_layers": {"layer-1": {"data": {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [ANILLO]}}]}}}}


@pytest.fixture
def herramientas():
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import ToolOutcome, registry
    from geo_copilot.platform.mcp.dialecto import geo_de_servidor
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

    ensure_core()
    todas = {t["name"]: t for t in json.loads(FIXTURE.read_text(encoding="utf-8"))}
    estados, nombres = {}, []
    for nombre in TOOLS:
        t = todas[nombre]
        tool = SimpleNamespace(name=nombre, inputSchema=t["inputSchema"], description=t.get("description") or nombre)
        est = EstadoTool("tn_ambiente", nombre, f"tn_ambiente__{nombre}", True, None, "read", "x",
                         geo_de_servidor(t["_meta"]["geo"], t["inputSchema"]), esquema=t["inputSchema"])
        cfg = SimpleNamespace(id="tn_ambiente", conformance="G1")
        cap = McpHub._capacidad(SimpleNamespace(), cfg, tool, est)  # type: ignore[arg-type]
        registry().register(dataclasses.replace(cap, executor=AsyncMock(return_value=ToolOutcome("x", success=True))),
                            replace=True)
        estados[est.nombre_llm] = est
        nombres.append(cap.tool_name)
    yield estados
    for n in nombres:
        registry().unregister(n)


def _espia(estados: dict, llamadas: list, enviados: list):
    from geo_copilot.platform.capabilities import ToolOutcome
    from geo_copilot.platform.mcp.hub import _resolver_geo

    async def espia(g, w, name, args):
        llamadas.append((name, dict(args or {})))
        if name in estados:
            resueltos, problema = await _resolver_geo(estados[name], WORKING, dict(args or {}))
            if problema:
                return ToolOutcome(problema, success=False)
            enviados.append((name, resueltos))
            return ToolOutcome('Resultado de «tn_ambiente»: {"estado": "encontrado", "datos": {"elementos": '
                               '[{"nombre": "Reserva Forestal Protectora Bosque Oriental de Bogotá"}]}}', success=True)
        return ToolOutcome(f"{name}: no aplica en esta prueba", success=False)

    return espia


@pytest.mark.asyncio
async def test_areas_protegidas_del_poligono_dibujado(herramientas, monkeypatch):
    from geo_copilot.orchestrator.nodes import agent_loop

    llamadas: list[tuple[str, dict]] = []
    enviados: list[tuple[str, dict]] = []
    monkeypatch.setattr(agent_loop, "dispatch_tool", _espia(herramientas, llamadas, enviados))
    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=4, react_token_budget=0, mcp_tools_umbral=25)
    hub = SimpleNamespace(resumen_prompt=lambda: "SERVICIOS MCP CONECTADOS:\n  - tn_ambiente (disponible)")
    estado = {"query": "¿qué áreas protegidas toca este polígono que dibujé?", "session_id": "s", "map_context": MAPA}
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, estado)
    print(f"\n[dialecto] {json.dumps(llamadas, ensure_ascii=False)}\n  enviados: "
          f"{json.dumps(enviados, ensure_ascii=False)}\n  {out.get('final_response')!r}")
    pedidos = [a for n, a in llamadas if n == TOOL]
    assert pedidos, llamadas
    # el LLM pasa una REFERENCIA (no escribe el GeoJSON) …
    assert str(pedidos[0].get("poligono")).strip("`") in ("dibujo", "layer-1", DIBUJO_DS, "Área 1"), pedidos
    # … y el núcleo pone el Polygon del dibujo
    poligono = json.loads(json.dumps(next(a for n, a in enviados if n == TOOL)["poligono"]))
    assert poligono == {"type": "Polygon", "coordinates": [ANILLO]}, enviados
