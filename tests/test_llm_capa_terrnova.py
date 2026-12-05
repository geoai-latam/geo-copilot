"""«Muéstrame en el mapa las sedes educativas de Zipaquirá» deja UNA capa de 112 con sus atributos (LLM REAL).

PR 6 + PR 7 (plan cliente Terrnova): antes la capa quedaba en 50 rasgos sin columnas y con el nombre de la
fuente. Las herramientas son las REALES de `tools/list` de producción (fixture), el servidor es la entrada
`tn_territorio` del YAML (con su `Policy.paginar`) y la ejecución es la real (`ejecutar_tool`); solo la
conexión responde con sobres grabados de producción (2026-11-29).

Ejecutar: pytest -m llm tests/test_llm_capa_terrnova.py -s
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip
from tests.test_mcp_capa_rt1 import Store, sobre

pytestmark = pytest.mark.llm

FIXTURES = Path(__file__).parent / "fixtures" / "terrnova_sedes"
RAIZ = Path(__file__).resolve().parents[1]


def _servidor(llamadas: list):
    """El hub con `tn_territorio` del YAML y sus dos herramientas reales; la conexión, con sobres grabados."""
    from geo_copilot.platform.mcp.config import cargar
    from geo_copilot.platform.mcp.dialecto import geo_de_servidor
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

    cfg = next(s for s in cargar(RAIZ / "config" / "mcp_servers.yaml").servers if s.id == "tn_territorio")

    class Con:
        async def call_tool(self, tool, args):
            llamadas.append((tool, dict(args)))
            zipa = "zipaquir" in str(args.get("municipio_divipola") or args.get("nombre") or "").casefold() \
                or args.get("municipio_divipola") == "25899"
            if tool == "dane_divipola_buscar" and zipa:
                sc = sobre("divipola_zipaquira")
            elif tool == "dane_sedes_educativas_municipio" and zipa and args.get("por_pagina") == 1000:
                sc = sobre("zipa_1000")
            else:
                sc = {"error": f"sin sobre grabado para {tool} {args}", "codigo": "no_encontrado"}
            return SimpleNamespace(content=[], isError=False, structuredContent=sc)

    hub = McpHub(SimpleNamespace(servers=[]))  # type: ignore[arg-type]
    hub.conexiones = {cfg.id: Con()}  # type: ignore[dict-item]
    caps = []
    for t in json.loads((FIXTURES / "tools.json").read_text(encoding="utf-8")):
        geo = geo_de_servidor((t.get("_meta") or {}).get("geo"), t["inputSchema"])
        est = EstadoTool(cfg.id, t["name"], f"{cfg.id}__{t['name']}", True, None, "read", "x", geo,
                         descripcion=t["description"], esquema=t["inputSchema"])
        tool = SimpleNamespace(name=t["name"], inputSchema=t["inputSchema"], description=t["description"])
        caps.append(hub._capacidad(cfg, tool, est))
    return hub, cfg, caps


@pytest.mark.asyncio
async def test_sedes_de_zipaquira_en_una_capa_completa_con_atributos(monkeypatch):
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.orchestrator.nodes import agent_loop
    from geo_copilot.platform.capabilities import registry

    ensure_core()
    store = Store()
    monkeypatch.setattr("geo_copilot.platform.workspace.context.store_actual", lambda: store)
    llamadas: list[tuple[str, dict]] = []
    hub, cfg, caps = _servidor(llamadas)
    for cap in caps:
        registry().register(cap, replace=True)
    try:
        graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
        ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=5, react_token_budget=0,
                            mcp_tools_umbral=25)
        resumen = SimpleNamespace(resumen_prompt=lambda: f"SERVICIOS MCP CONECTADOS:\n  - {cfg.id} (disponible)")
        estado = {"query": "muéstrame en el mapa las sedes educativas de Zipaquirá", "session_id": "s",
                  "map_context": {"layers": []}}
        with patch.object(agent_loop, "get_settings", return_value=ajustes), \
                patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=resumen):
            out = await agent_loop.run(graph, estado)
    finally:
        for cap in caps:
            registry().unregister(cap.tool_name)
    respuesta = str(out.get("final_response") or "")
    print(f"\n[capa terrnova] {json.dumps(llamadas, ensure_ascii=False)}\n  capas: "
          f"{[(len(fc['features'])) for fc in store.capas.values()]}\n  {respuesta!r}")
    sedes = [a for t, a in llamadas if t == "dane_sedes_educativas_municipio"]
    assert sedes, llamadas
    assert len(store.capas) == 1, llamadas  # UNA capa
    feats = next(iter(store.capas.values()))["features"]
    assert len(feats) == 112 and len({f["properties"]["codigo_dane"] for f in feats}) == 112
    assert {"nombre", "sector", "zona"} <= set(feats[0]["properties"])
    ref = out.get("result_layer_ref") or {}
    assert ref.get("feature_count") == 112 and "muestra" not in str(ref.get("name"))
    assert "112" in respuesta  # cuenta las que hay, no una página
    assert "50" not in respuesta.replace("1.050", ""), respuesta
