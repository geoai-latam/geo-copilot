"""B3 (auditoría con Terrnova, 2026-11-03): el seguimiento no entrega un dato que no está en sus hechos.

En una pregunta de seguimiento el agente contestó una cifra sin llamar ninguna herramienta: el
seguimiento solo escribe texto y era su propio juez. Ahora su borrador pasa por un juicio aparte (el
LLM, viendo los hechos y el borrador); si dice que un dato no está respaldado, el turno pasa a quien
consulta. Aquí el LLM es de mentira: las pruebas fijan la tubería, no el juicio (ese va con -m llm).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

CAPA = {"features": [{"geometry": {"type": "Polygon"}, "properties": {"nombre": "Chía"}}]}


class _LLM:
    """Responde el borrador del seguimiento y, cuando se le pide la función, el juicio de respaldo."""

    def __init__(self, borrador: str, juicio: dict | None):
        self.borrador = borrador
        self.juicio = juicio
        self.juicios: list[str] = []

    async def chat(self, mensajes, tools=None, **_kw):
        if not tools:
            return SimpleNamespace(content=json.dumps(
                {"necesita_ejecutar": False, "motivo": "", "respuesta": self.borrador}), tool_calls=None)
        self.juicios.append(mensajes[-1].content)
        if self.juicio is None:
            raise RuntimeError("el modelo no respondió")
        nombre = tools[0]["function"]["name"]
        return SimpleNamespace(content="", tool_calls=[
            {"id": "c1", "function": {"name": nombre, "arguments": json.dumps(self.juicio)}}])


async def _seguimiento(llm: _LLM, pregunta: str) -> dict:
    from geo_copilot.agents.insights_agent.agent import InsightsAgent

    return await InsightsAgent(llm_client=llm).handle_follow_up(pregunta, previous_geojson=CAPA)


@pytest.mark.asyncio
async def test_una_cifra_sin_respaldo_no_se_entrega_y_el_turno_pasa_a_consultar():
    llm = _LLM("Chía tiene 150.000 habitantes.",
               {"respaldada": False, "que_consultar": "la población de Chía hoy"})
    out = await _seguimiento(llm, "¿y cuántos habitantes tiene?")
    assert out.get("necesita_ejecutar") is True
    assert "población de Chía" in out["motivo_ejecutar"]
    assert "final_response" not in out  # la cifra inventada no llega al usuario
    # el juicio ve los hechos que tenía el seguimiento y el borrador
    assert "Capa de esa última consulta: 1 features" in llm.juicios[0]
    assert "Chía tiene 150.000 habitantes." in llm.juicios[0]


@pytest.mark.asyncio
async def test_lo_que_esta_en_los_hechos_se_responde_con_texto():
    llm = _LLM("En el mapa hay 1 elemento.", {"respaldada": True, "que_consultar": ""})
    out = await _seguimiento(llm, "¿cuántos hay en el mapa?")
    assert out["final_response"] == "En el mapa hay 1 elemento."
    assert not out.get("necesita_ejecutar")


@pytest.mark.asyncio
async def test_si_el_juicio_falla_se_conserva_el_seguimiento():
    # como el verificador de la respuesta directa: sin juicio no se inventa uno
    out = await _seguimiento(_LLM("En el mapa hay 1 elemento.", None), "¿cuántos hay en el mapa?")
    assert out["final_response"] == "En el mapa hay 1 elemento."


@pytest.mark.asyncio
async def test_el_nodo_manda_el_dato_sin_respaldo_al_bucle(monkeypatch):
    from geo_copilot.orchestrator.nodes import agent_loop
    from geo_copilot.orchestrator.nodes import insights as nodo

    llm = _LLM("Chía tiene 150.000 habitantes.", {"respaldada": False, "que_consultar": "la población de Chía"})
    from geo_copilot.agents.insights_agent.agent import InsightsAgent

    graph = SimpleNamespace(insights_agent=InsightsAgent(llm_client=llm))
    bucle = AsyncMock(return_value={"final_response": "Según el DANE, …"})
    monkeypatch.setattr(agent_loop, "run", bucle)
    monkeypatch.setattr("geo_copilot.orchestrator.graph._resolve_react_policy", lambda _s: "hybrid")
    out = await nodo.run(graph, {"intent": "follow_up", "query": "¿y cuántos habitantes tiene?",
                                 "previous_geojson": CAPA})
    assert out["final_response"] == "Según el DANE, …"
    assert bucle.await_args.args[1]["interpretacion_previa"] == "la población de Chía"


@pytest.mark.asyncio
async def test_con_politica_clasica_el_usuario_no_ve_el_motivo_interno_ni_la_cifra_del_borrador(monkeypatch):
    # Revisión de B3: el motivo lo escribe un LLM que vio el SQL y las filas; no se le muestra al usuario
    # (va al log) y la cifra del borrador tampoco.
    from geo_copilot.agents.insights_agent.agent import InsightsAgent
    from geo_copilot.orchestrator.nodes import insights as nodo

    llm = _LLM("Chía tiene 150.000 habitantes.", {"respaldada": False, "que_consultar": "la población de Chía"})
    graph = SimpleNamespace(insights_agent=InsightsAgent(llm_client=llm))
    monkeypatch.setattr("geo_copilot.orchestrator.graph._resolve_react_policy", lambda _s: "never")
    out = await nodo.run(graph, {"intent": "follow_up", "query": "¿y cuántos habitantes tiene?",
                                 "previous_geojson": CAPA})
    assert "consultarlo o calcularlo" in out["final_response"]
    assert "la población de Chía" not in out["final_response"]
    assert "150.000" not in out["final_response"]


def test_el_juicio_pide_el_dato_a_consultar_sin_copiar_la_respuesta():
    from geo_copilot.core import verificador_hechos as vh

    campo = vh._ESQUEMA_RESPALDO["properties"]["que_consultar"]["description"]
    assert "SIN copiar" in campo
    assert "No copies cifras" in vh._PROMPT_RESPALDO


@pytest.mark.asyncio
async def test_el_juicio_separa_instrucciones_y_datos_y_su_fallo_se_cuenta(monkeypatch):
    # V5 EH.6: instrucciones y datos en un solo mensaje de usuario dispararon Prompt Shields («jailbreak»);
    # fallando abierto, sin contarlo B3 quedaba apagado en silencio.
    from geo_copilot.core import verificador_hechos as vh
    from geo_copilot.platform import observabilidad

    vistos: list = []

    class LLM:
        async def chat(self, mensajes, tools=None, **_kw):
            vistos.append(mensajes)
            raise RuntimeError("bloqueado por el filtro")

    fallos: list[str] = []
    monkeypatch.setattr(observabilidad, "registrar_juicio_fallo", fallos.append)
    assert await vh.dato_sin_respaldo(LLM(), "HECHO: 1 capa", "Chía tiene 150.000 habitantes.") is None
    sistema, usuario = vistos[0][0], vistos[0][1]
    assert sistema.role == "system" and "No copies cifras" in sistema.content and "150.000" not in sistema.content
    assert usuario.role == "user" and "HECHO: 1 capa" in usuario.content and "150.000" in usuario.content
    assert fallos and set(fallos) == {"dato_sin_respaldo"}
