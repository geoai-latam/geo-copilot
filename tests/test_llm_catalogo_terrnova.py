"""Con las 493 herramientas REALES de Terrnova conectadas, el agente elige la del catastro de Bogotá, la de la
vereda y la del POT (plan del cliente de Terrnova, PR 2).

2026-11-29, navegador: «¿cuál es el valor del m² de referencia de este predio de Bogotá?» no usaba
`uaecd_valor_referencia_en_punto`: territorio quedaba fuera del catálogo por el tope en orden alfabético y
las copias de `dane_divipola_buscar` llenaban los cupos de la preselección. Las herramientas se arman con el
`McpHub._capacidad` de producción; las de Terrnova no se llaman (un espía responde), el resto del bucle es
el real. Se mira la PRIMERA herramienta de datos que llama y que llegue en pocos pasos.
"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip
from tests.test_mcp_catalogo_terrnova import _yaml, capacidades_reales

pytestmark = pytest.mark.llm

DIVIPOLA = "dane_divipola_buscar"


@pytest.fixture
def conectadas():
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import registry

    ensure_core()
    caps = capacidades_reales()
    for c in caps:
        registry().register(dataclasses.replace(c), replace=True)
    yield caps
    for c in caps:
        registry().unregister(c.tool_name)


def _resumen(caps) -> str:
    """El `resumen_prompt` del hub, como lo arma producción: una línea por servidor."""
    lineas = ["SERVICIOS MCP CONECTADOS (sus herramientas llevan el prefijo `<servicio>__`):"]
    for sid, cfg in _yaml().items():
        n = sum(1 for c in caps if c.provider == f"mcp:{sid}")
        if n:
            lineas.append(f"  - {sid} (disponible; {n} herramientas): {cfg['description'][:160]}")
    return "\n".join(lineas)


async def _correr(query: str, conectadas) -> list[str]:
    from geo_copilot.orchestrator.nodes import agent_loop
    from geo_copilot.platform.capabilities import ToolOutcome

    real = agent_loop.dispatch_tool
    llamadas: list[str] = []

    async def espia(g, w, name, args):
        llamadas.append(name)
        if not name.startswith(("tn_", "lugares__")):
            return await real(g, w, name, args)
        if name.endswith(DIVIPOLA):
            datos = {"estado": "encontrado", "datos": [{"codigo": "25175", "municipio": "Chía",
                                                         "departamento": "Cundinamarca"}]}
        else:
            datos = {"estado": "encontrado", "datos": {"nota": "dato de prueba"}}
        return ToolOutcome(f"Resultado de «{name.split('__')[0]}»: {json.dumps(datos, ensure_ascii=False)}",
                           success=True)

    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=5, react_token_budget=0, mcp_tools_umbral=25,
                        mcp_preseleccion_k=8, mcp_catalogo_max_chars=6000)
    hub = SimpleNamespace(resumen_prompt=lambda: _resumen(conectadas))
    with patch.object(agent_loop, "dispatch_tool", espia), patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, {"query": query, "session_id": "s"})
    print(f"\n[catalogo] {query!r} → {llamadas}\n  {str(out.get('final_response'))[:300]!r}")
    return llamadas


def _primera_de_datos(llamadas: list[str]) -> tuple[int, str]:
    """La primera herramienta de un servicio que no es la búsqueda de herramientas ni la del código DIVIPOLA."""
    return next((i, n) for i, n in enumerate(llamadas)
                if n.startswith("tn_") and not n.endswith(DIVIPOLA))


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "herramienta"), [
    ("¿Cuál es el valor del m² de referencia del suelo en el punto 4.6486, -74.0628 de Bogotá?",
     "uaecd_valor_referencia_en_punto"),
    ("¿En qué vereda queda el punto de latitud 4.8590 y longitud -74.0390?", "igac_vereda_en_punto"),
    ("¿Cuál es el POT vigente de Chía y cuándo se adoptó?", "pot_vigencia_municipio"),
])
async def test_elige_la_herramienta_de_terrnova(query, herramienta, conectadas):
    llamadas = await _correr(query, conectadas)
    i, nombre = _primera_de_datos(llamadas)
    assert nombre.split("__", 1)[1] == herramienta, llamadas
    # en pocos pasos: a lo sumo buscar la herramienta y el código DIVIPOLA antes
    previas = [n for n in llamadas[:i] if n != "find_tools" and not n.endswith(DIVIPOLA)]
    assert i <= 2 and not previas, llamadas
