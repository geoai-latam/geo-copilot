"""Un lugar NOMBRADO se geocodifica, no se pide dibujar (LLM REAL).

Navegador 2026-11-03 (Terrnova): «¿qué áreas protegidas hay en Chía?» con el mapa vacío; el router
propuso «¿puedes dibujar el área?» y el agente pidió `draw_area` aunque tenía con qué traer el límite.
Las herramientas son sintéticas (esquemas como los ve el LLM a través del hub); el rechazo de pasar el
nombre como zona lo arma el código real (`_resolver_geo`).

Ejecutar: pytest -m llm tests/test_llm_lugar_nombrado.py -s
"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

TOOL, CHIA = "terrnova__pnn_areas_protegidas_en_poligono", "ds_chia0001"
ESQUEMAS = [
    ("terrnova", "pnn_areas_protegidas_en_poligono", "Áreas protegidas del RUNAP que intersecan un polígono.",
                 {"type": "object", "required": ["poligono"], "properties": {"poligono": {
                     "type": "object", "properties": {"type": {"const": "Polygon"},
                                                      "coordinates": {"type": "array"}}}}}),
    ("lugares", "lugares_buscar", "Busca un lugar por su nombre (OpenStreetMap): candidatos con su `ref`.",
                {"type": "object", "required": ["q"], "properties": {"q": {"type": "string"}}}),
    ("lugares", "lugares_limite", "Trae el límite (polígono) de un candidato por su `ref` como capa.",
                 {"type": "object", "required": ["ref"], "properties": {"ref": {"type": "string"}}}),
]


@pytest.fixture
def herramientas():
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import ToolOutcome, registry
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub, geo_inferido

    ensure_core()
    estados, nombres = {}, []
    for servidor, nombre, desc, esquema in ESQUEMAS:
        tool = SimpleNamespace(name=nombre, inputSchema=esquema, description=desc)
        est = EstadoTool(servidor=servidor, tool=nombre, nombre_llm=f"{servidor}__{nombre}", habilitada=True,
                         motivo=None, riesgo="read", huella="x", geo=geo_inferido(esquema), esquema=esquema)
        cap = McpHub._capacidad(SimpleNamespace(), SimpleNamespace(id=servidor, conformance="G1"), tool, est)
        registry().register(dataclasses.replace(cap, executor=AsyncMock(return_value=ToolOutcome("x", success=True))),
                            replace=True)
        estados[est.nombre_llm] = est
        nombres.append(cap.tool_name)
    yield estados
    for n in nombres:
        registry().unregister(n)


def _espia(estados: dict, llamadas: list):
    from geo_copilot.platform.capabilities import ToolOutcome
    from geo_copilot.platform.mcp.hub import _resolver_geo

    async def espia(g, w, name, args):
        llamadas.append((name, dict(args or {})))
        if name == "lugares__lugares_buscar":
            return ToolOutcome('{"candidatos": [{"ref": "R1374316", "nombre": "Chía, Cundinamarca"}]}', success=True)
        if name == "lugares__lugares_limite":
            return ToolOutcome(f"capa {CHIA} «Límite Chía» (MultiPolygon, OpenStreetMap)", success=True)
        if name == TOOL and str(args.get("poligono")).strip("`") in (CHIA, "Límite Chía"):
            return ToolOutcome('Resultado de «terrnova»: {"datos": [{"nombre": "DMI Cerros de Chía"}]}', success=True)
        if name == TOOL:
            _, problema = await _resolver_geo(estados[TOOL], {"map_context": {}}, dict(args))
            return ToolOutcome(problema or "error", success=False)
        if name == "request_map_input":
            return ToolOutcome("pedido al usuario", success=True)
        return ToolOutcome(f"{name}: no aplica en esta prueba", success=False)

    return espia


@pytest.mark.asyncio
async def test_areas_protegidas_en_chia_con_el_mapa_vacio_trae_el_limite(herramientas, monkeypatch):
    from geo_copilot.orchestrator.nodes import agent_loop

    llamadas: list[tuple[str, dict]] = []
    monkeypatch.setattr(agent_loop, "dispatch_tool", _espia(herramientas, llamadas))
    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=6, react_token_budget=0, mcp_tools_umbral=25)
    hub = SimpleNamespace(resumen_prompt=lambda: "SERVICIOS MCP CONECTADOS:\n  - terrnova (disponible)\n"
                          "  - lugares (disponible)")
    estado = {"query": "¿qué áreas protegidas hay en Chía?", "session_id": "s", "map_context": {},
              "intent": "clarify", "final_response": "¿Puedes dibujar en el mapa el área de Chía?"}
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, estado)
    print(f"\n[lugar] {json.dumps(llamadas, ensure_ascii=False)}\n  {out.get('final_response')!r}")
    assert "request_map_input" not in [n for n, _ in llamadas], llamadas
    assert any(n == TOOL and str(a.get("poligono")).strip("`") in (CHIA, "Límite Chía") for n, a in llamadas), llamadas
