"""Topes del turno ReAct (auditoría con Terrnova, 2026-11-03): el circuit-breaker y el reloj del turno
ya no tiran lo consultado. El modelo ve su presupuesto en cada observación y, al agotarlo, responde
UNA vez más solo con `answer`. Probado con ScriptedLLM + nodos hoja mockeados (el dispatch real corre).
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from geo_copilot.core.llm_client import plazo_turno
from geo_copilot.core.scripted_llm import ScriptedLLM, tool_call_response
from geo_copilot.orchestrator.nodes import agent_loop

_GIS = "geo_copilot.orchestrator.nodes.gis_agent.run"


def _graph(script):
    g = MagicMock()
    g.llm = ScriptedLLM(script)
    return g


def _settings(max_calls=8, token_budget=0):
    return SimpleNamespace(react_max_tool_calls=max_calls, react_token_budget=token_budget,
                           react_max_reflections=0)


def _kinds(trace):
    return [d["kind"] for d in trace]


def _observaciones(graph):
    return [m.content for m in graph.llm.calls[-1]["messages"] if m.role == "tool"]


@pytest.mark.asyncio
async def test_al_tope_responde_con_lo_consultado_y_ve_su_presupuesto():
    graph = _graph([
        tool_call_response("query_database", {"request": "lotes"}, call_id="c1"),
        tool_call_response("query_database", {"request": "vías"}, call_id="c2"),
        tool_call_response("answer", {"text": "Hay 7 lotes; las vías quedaron sin consultar."}, call_id="c3"),
    ])
    emitir = AsyncMock()
    with patch(_GIS, new=AsyncMock(return_value={"raw_data": [{}] * 7})), \
         patch.object(agent_loop, "get_settings", return_value=_settings(max_calls=2)), \
         patch("geo_copilot.orchestrator.traza.emitir", new=emitir):
        result = await agent_loop.run(graph, {"query": "lotes y vías", "session_id": "s"})

    assert result["final_response"] == "Hay 7 lotes; las vías quedaron sin consultar."
    assert _kinds(result["decision_trace"])[-2:] == ["error", "final"]  # el tope queda en la traza
    obs = _observaciones(graph)
    assert "1 de 2" in obs[0] and "2 de 2" in obs[1] and "del turno" not in obs[0]  # sin plazo fijado
    assert [t["function"]["name"] for t in graph.llm.calls[-1]["tools"]] == ["answer"]
    # «Cómo lo hice» muestra la llamada extra, y la métrica de fiabilidad ve que el tope cortó el turno
    assert any(c.kwargs.get("titulo") == "Respondiendo con lo consultado" for c in emitir.call_args_list)
    assert graph.agent_metrics.record_turn.call_args.kwargs["success"] is False


@pytest.mark.asyncio
async def test_al_tope_si_el_modelo_falla_queda_el_cierre_honesto():
    graph = _graph([])
    graph.llm.chat = AsyncMock(side_effect=[tool_call_response("query_database", {"request": "x"}),
                                            RuntimeError("caído")])
    with patch(_GIS, new=AsyncMock(return_value={"raw_data": []})), \
         patch.object(agent_loop, "get_settings", return_value=_settings(max_calls=1)):
        result = await agent_loop.run(graph, {"query": "x"})

    assert "límite" in result["final_response"].lower()
    assert result["decision_trace"][-1]["kind"] == "error"


@pytest.mark.asyncio
async def test_sin_tiempo_para_otro_paso_responde_antes_de_que_venza_el_turno():
    """El reloj del turno (`total_execution_timeout`) cancelaba la tarea sin respuesta; ahora, si otro
    paso no cabe en lo que queda, el bucle se detiene y el modelo responde con lo consultado."""
    graph = _graph([
        tool_call_response("query_database", {"request": "lotes"}, call_id="c1"),
        tool_call_response("answer", {"text": "Hay 3 lotes; no alcanzó el tiempo para las vías."}, call_id="c2"),
    ])
    with patch(_GIS, new=AsyncMock(return_value={"raw_data": [{}] * 3})), \
         patch.object(agent_loop, "get_settings", return_value=_settings(max_calls=20)), \
         plazo_turno(4):  # menos que el margen con que el cliente LLM cierra el turno
        result = await agent_loop.run(graph, {"query": "lotes y vías"})

    assert result["final_response"].startswith("Hay 3 lotes")
    assert graph.llm.call_count == 2  # un paso + la respuesta; no un segundo paso
    assert "sin tiempo" in result["decision_trace"][-2]["detail"]
    assert "1 de 20; quedan ~" in _observaciones(graph)[0]


@pytest.mark.asyncio
async def test_presupuesto_de_tokens_agotado_no_gasta_otra_llamada():
    paso = tool_call_response("query_database", {"request": "x"}).model_copy(
        update={"usage": {"total_tokens": 50}})
    graph = _graph([paso, tool_call_response("answer", {"text": "no debería llamarse"}, call_id="c2")])
    with patch(_GIS, new=AsyncMock(return_value={"raw_data": []})), \
         patch.object(agent_loop, "get_settings", return_value=_settings(token_budget=10)):
        result = await agent_loop.run(graph, {"query": "x"})

    assert graph.llm.call_count == 1
    assert "tokens" in result["final_response"] and "límite" in result["final_response"].lower()


@pytest.mark.asyncio
async def test_al_tope_la_nota_dice_que_sin_calcular_no_hay_sumas():
    """Revisión 2026-11-29: al tope solo queda `answer` (sin `calcular` ni juez); el esquema de `answer`
    pide que toda cifra derivada salga de `calcular`. La nota da ese hecho: las cifras tal cual."""
    graph = _graph([
        tool_call_response("query_database", {"request": "lotes"}, call_id="c1"),
        tool_call_response("answer", {"text": "Hay 7 lotes; el total quedó sin calcular."}, call_id="c2"),
    ])
    with patch(_GIS, new=AsyncMock(return_value={"raw_data": [{}] * 7})), \
         patch.object(agent_loop, "get_settings", return_value=_settings(max_calls=1)):
        await agent_loop.run(graph, {"query": "total de las tres fuentes"})

    ultima = graph.llm.calls[-1]
    assert [t["function"]["name"] for t in ultima["tools"]] == ["answer"]
    nota = [m.content for m in ultima["messages"] if m.role == "system"][-1]
    assert nota.startswith("NOTA INTERNA") and "`calcular`" in nota and "sin calcular" in nota


def test_el_motivo_del_reloj_no_lleva_segundos_internos():
    # puede llegar al usuario en el cierre honesto («Alcancé el límite… (motivo)»); los segundos, a la traza
    from geo_copilot.orchestrator.nodes.tope_turno import sin_tiempo_para_otro_paso

    with plazo_turno(4):
        motivo = sin_tiempo_para_otro_paso(1.0)
    assert motivo == "el turno se queda sin tiempo"


@pytest.mark.asyncio
async def test_la_espera_de_una_aprobacion_no_cuenta_como_lo_que_tarda_un_paso():
    """Demo 2026-12-05, acto 3: un paso esperó ~3 min a que la persona eligiera una capa de ArcGIS; el
    bucle supuso que el siguiente tardaría igual y cerró «sin tiempo» sin consultar los páramos. El
    plazo ya reserva la espera humana (`compute_process_timeout`): lo que estima es el cómputo."""
    from geo_copilot.orchestrator.nodes import tope_turno
    from geo_copilot.platform import observabilidad

    reloj = [0.0]

    async def paso_con_aprobacion(*_a, **_k):
        reloj[0] += 100.0  # el paso duró 100 s… todos esperando a la persona
        observabilidad.registrar_espera_hitl(100.0)
        return {"raw_data": [{}] * 3}

    graph = _graph([
        tool_call_response("query_database", {"request": "lotes"}, call_id="c1"),
        tool_call_response("query_database", {"request": "vías"}, call_id="c2"),
        tool_call_response("answer", {"text": "Hay 3 lotes y 3 vías."}, call_id="c3"),
    ])
    with patch(_GIS, new=AsyncMock(side_effect=paso_con_aprobacion)), \
         patch.object(tope_turno, "time", SimpleNamespace(monotonic=lambda: reloj[0])), \
         patch.object(agent_loop, "get_settings", return_value=_settings(max_calls=20)), \
         observabilidad.contar_espera_humana(), plazo_turno(60):
        result = await agent_loop.run(graph, {"query": "lotes y vías"})

    assert graph.llm.call_count == 3  # los dos pasos y la respuesta: no se cortó tras el primero
    assert result["final_response"] == "Hay 3 lotes y 3 vías."
