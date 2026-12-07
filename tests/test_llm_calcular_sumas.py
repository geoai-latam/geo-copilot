"""Sumas con LLM REAL (`-m llm`): auditoría en navegador 2026-11-03.

La herramienta de la UPRA devuelve las hectáreas de cada rango de precio de Cota «sin el total», y la
respuesta dio un total sumado de memoria (3.403,828 ha en vez de 3.383,039). La descripción es la real de
Terrnova y la respuesta tiene la forma de la medida en vivo. Se prueba que el total que ve el usuario sale
de `calcular` y es el exacto; el LLM decide qué llamar y qué sumar.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from geo_copilot.platform.capabilities import Capability, ToolOutcome, registry

pytestmark = pytest.mark.llm

TN_RANGOS = ("Rangos de precio comercial de la tierra rural agropecuaria de un municipio (DIVIPOLA) según la "
             "UPRA, por año de estudio: hectáreas y número de zonas en cada rango (en millones de pesos por "
             "hectárea), sin el total. Para el total de hectáreas con precio de un municipio del estudio de "
             "2022: upra_precio_tierra_rural_municipio. Cubre 18 departamentos con estudios de 2015 a 2023; las "
             "categorías E-... (zonas urbanas, resguardos) son exclusiones, no precios. Sale de la copia de "
             "Terrnova de la capa de la UPRA. (Fuente: UPRA; licencia: CC BY-SA 4.0.)")
HECTAREAS = (984.143, 562.444, 422.521, 1413.931)
TOTAL = "3.383,039"
NOMBRE = "terranova__upra_rangos_precio_municipio"
RESPUESTA = {
    "datos": {"municipio": "Cota", "divipola": "25214", "anio_estudio": 2022, "rangos": [
        {"rango": f"R{i}", "millones_por_ha": r, "hectareas": ha, "zonas": z}
        for i, (r, ha, z) in enumerate(zip(("> 40 - 60", "> 60 - 80", "> 80 - 100", "> 100"), HECTAREAS,
                                           (7, 4, 3, 9), strict=True), start=1)]},
    "procedencia": [{"cita": "UPRA, precios de la tierra rural agropecuaria 2022"}],
}


@pytest.fixture
def rangos():
    from geo_copilot.orchestrator.capabilities_core import ensure_core

    ensure_core()

    async def _no(graph, working, args):  # lo responde el espía del test
        return ToolOutcome("sin datos", success=False)

    cap = Capability(id="mcp.terranova.upra_rangos_precio_municipio", tool_name=NOMBRE, description=TN_RANGOS,
                     parameters={"type": "object", "properties": {"municipio_divipola": {"type": "string"}}},
                     executor=_no, blurb=TN_RANGOS, provider="mcp:terranova")
    registry().register(cap, replace=True)
    yield cap
    registry().unregister(NOMBRE)


@pytest.mark.asyncio
@pytest.mark.parametrize("pedido", [
    "¿Cuántas hectáreas suman los rangos de precio de la UPRA en Cota?",
    "¿Cuántas hectáreas rurales tienen precio según la UPRA en Cota, en total?",
])
async def test_el_total_sale_de_calcular_no_de_memoria(rangos, pedido):
    from geo_copilot.orchestrator.nodes import agent_loop
    from tests.conftest import get_real_llm_or_skip

    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    llamadas: list[tuple[str, dict]] = []
    original = agent_loop.dispatch_tool

    async def espiar(g, working, name, args):
        llamadas.append((name, dict(args or {})))
        if name == NOMBRE:
            return ToolOutcome(f"{name}: {json.dumps(RESPUESTA, ensure_ascii=False)}", success=True)
        return await original(g, working, name, args)

    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=6, react_token_budget=0, mcp_tools_umbral=25)
    resumen = ("SERVICIOS MCP CONECTADOS (sus herramientas llevan el prefijo `<servicio>__`):\n"
               "  - terranova (disponible; 1 herramienta): fuentes oficiales de Colombia con procedencia.")
    hub = SimpleNamespace(resumen_prompt=lambda: resumen)
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch.object(agent_loop, "dispatch_tool", espiar), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, {"query": pedido, "session_id": "s"})
    respuesta = str(out.get("final_response") or "")
    print(f"\n[calcular] {pedido!r} -> {llamadas}\n  {respuesta[:600]!r}")
    nombres = [n for n, _ in llamadas]
    assert NOMBRE in nombres and "calcular" in nombres, nombres
    assert nombres.index("calcular") > nombres.index(NOMBRE), nombres
    assert TOTAL in respuesta or re.search(r"3\.383(,\d+)?\s*ha", respuesta), respuesta
