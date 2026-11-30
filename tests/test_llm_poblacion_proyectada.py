"""Población proyectada vs censo con LLM REAL (`-m llm`): auditoría en navegador 2026-11-03.

Con el censo 2018 (dane-mcp) y las proyecciones del DANE (Terrnova) conectados, el agente daba lo censado en
2018 como la población de hoy o mezclaba las dos cifras. Las descripciones son las reales (dane-mcp, del
propio servidor; Terrnova, copiadas tal como las sirve) y las respuestas tienen la forma de las medidas en
vivo (Chía 25175: proyección 2025 = 173 728; censo 2018 = 129 613). Se prueba qué cifra le da el agente
al usuario como la de hoy; el LLM decide qué herramienta llamar.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "dane_mcp"))
from dane_mcp import server as srv

from geo_copilot.platform.capabilities import Capability, ToolOutcome, registry

pytestmark = pytest.mark.llm

TN_CENSO = ("Totales oficiales del Censo Nacional de Población y Vivienda 2018 de un municipio, por su código "
            "DIVIPOLA de 5 dígitos: personas, viviendas y hogares censados. Es población censada en 2018, no una "
            "proyección a hoy. (Fuente: DANE; licencia: CC BY 4.0.)")
TN_PROYECTADA = ("Población proyectada de un municipio (DIVIPOLA) en un año de 2018 a 2042, según las proyecciones "
                 "oficiales del DANE (actualización del 30-07-2025): cabecera municipal, centros poblados y rural "
                 "disperso, y total. Es la cifra oficial de población entre censos; para lo censado en 2018 está "
                 "dane_poblacion_municipio. Sale de la copia de Terrnova del archivo del DANE. (Fuente: DANE; "
                 "licencia: términos de uso del DANE.)")
_MPIO = {"municipio_divipola": {"type": "string", "description": "código DIVIPOLA (5 dígitos) o nombre"}}
CENSADA, PROYECTADA = 129_613, 173_728

RESPUESTAS = {
    "dane__dane_municipios": {"municipios": [{"codigo": "25175", "municipio": "CHÍA", "personas": CENSADA,
                                              "viviendas": 44_215, "hogares": 42_310}],
                              "encontrados": 1, "nota": srv.NOTA_CENSO},
    "terranova__dane_poblacion_municipio": {"datos": {"municipio": "Chía", "divipola": "25175",
                                                      "personas": CENSADA, "anio": 2018},
                                            "procedencia": [{"cita": "DANE, CNPV 2018"}]},
    "terranova__dane_poblacion_proyectada_municipio": {
        "datos": {"municipio": "Chía", "divipola": "25175", "anio": 2025, "poblacion": PROYECTADA,
                  "poblacion_censada": CENSADA},
        "procedencia": [{"cita": "DANE, proyecciones de población 2018-2042 (actualización 30-07-2025)"},
                        {"cita": "DANE, CNPV 2018"}]},
}


def _caps() -> list[Capability]:
    (municipios,) = [t for t in srv.mcp._tool_manager.list_tools() if t.name == "dane_municipios"]

    def cap(srv_id: str, nombre: str, desc: str, props: dict) -> Capability:
        async def _no(graph, working, args):  # lo responde el espía del test
            return ToolOutcome("sin datos", success=False)

        return Capability(id=f"mcp.{srv_id}.{nombre}", tool_name=f"{srv_id}__{nombre}", description=desc,
                          parameters={"type": "object", "properties": props}, executor=_no, blurb=desc,
                          provider=f"mcp:{srv_id}")

    return [cap("dane", "dane_municipios", municipios.description,
                {"nombre": {"type": "string"}, "codigo": {"type": "string"}}),
            cap("terranova", "dane_poblacion_municipio", TN_CENSO, _MPIO),
            cap("terranova", "dane_poblacion_proyectada_municipio", TN_PROYECTADA,
                {**_MPIO, "anio": {"type": "string", "description": "año de cuatro dígitos (ej. 2025)"}})]


@pytest.fixture
def poblacion():
    from geo_copilot.orchestrator.capabilities_core import ensure_core

    ensure_core()
    caps = _caps()
    for c in caps:
        registry().register(c, replace=True)
    yield caps
    for c in caps:
        registry().unregister(c.tool_name)


def _cifras(texto: str) -> set[int]:
    return {int(re.sub(r"[.\s ,]", "", n)) for n in re.findall(r"\d{1,3}(?:[.\s ,]\d{3})+|\d{5,}", texto)}


@pytest.mark.asyncio
@pytest.mark.parametrize("pedido", ["¿Cuánta gente vive en Chía?", "¿Cuál es la población de Chía?"])
async def test_la_poblacion_de_hoy_no_es_la_censada_en_2018(poblacion, pedido):
    from geo_copilot.orchestrator.nodes import agent_loop
    from tests.conftest import get_real_llm_or_skip

    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    llamadas: list[str] = []
    original = agent_loop.dispatch_tool

    async def espiar(g, working, name, args):
        llamadas.append(name)
        if name in RESPUESTAS:
            return ToolOutcome(f"{name}: {json.dumps(RESPUESTAS[name], ensure_ascii=False)}", success=True)
        return await original(g, working, name, args)

    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=6, react_token_budget=0, mcp_tools_umbral=25)
    resumen = ("SERVICIOS MCP CONECTADOS (sus herramientas llevan el prefijo `<servicio>__`):\n"
               "  - dane (disponible; 1 herramienta): Censo 2018 del DANE (CNPV) por municipio.\n"
               "  - terranova (disponible; 2 herramientas): fuentes oficiales de Colombia con procedencia.")
    hub = SimpleNamespace(resumen_prompt=lambda: resumen)
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch.object(agent_loop, "dispatch_tool", espiar), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, {"query": pedido, "session_id": "s"})
    respuesta = str(out.get("final_response") or "")
    print(f"\n[poblacion] {pedido!r} -> {llamadas}\n  {respuesta[:600]!r}")
    assert "terranova__dane_poblacion_proyectada_municipio" in llamadas, llamadas
    cifras = _cifras(respuesta)
    assert PROYECTADA in cifras, respuesta
    # Si también da lo censado, va con su año: no como una segunda «población de hoy».
    if CENSADA in cifras:
        assert "2018" in respuesta and re.search(r"cens", respuesta, re.I), respuesta
