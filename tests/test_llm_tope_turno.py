"""Tope del turno con LLM REAL (auditoría con Terrnova, 2026-11-03): una pregunta compuesta que no cabe
en el presupuesto. El modelo ve «n de M» en cada observación y, al agotarlo, responde solo con
`answer` usando lo consultado; debe dar las cifras que obtuvo y decir qué quedó sin consultar, sin
inventar las que faltan. La BD es simulada (devuelve hechos fijos); el bucle y el LLM son reales.

Ejecutar: pytest -m llm tests/test_llm_tope_turno.py -s
"""
from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from geo_copilot.core.llm_client import plazo_turno
from geo_copilot.orchestrator.nodes import agent_loop
from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

PREGUNTA = ("Consulta en la base de datos, por separado, cuántos lotes, cuántas vías, cuántas escuelas y "
            "cuántos hospitales hay.")
CONTEOS = [17, 42, 93, 61]  # lo que devuelve la BD, en el orden en que el modelo consulte


def _gis_simulado():
    """Cada consulta devuelve el siguiente conteo como una tabla de una fila (hecho, no juicio)."""
    pendientes = list(CONTEOS)

    async def _run(_graph, state):
        n = pendientes.pop(0) if pendientes else 0
        return {"raw_data": [{"total": n}], "sql_query": f"SELECT count(*) AS total  -- {state.get('query')}"}

    return _run


async def _turno(max_calls: int, plazo: float | None) -> tuple[dict, MagicMock]:
    graph = MagicMock()
    graph.llm = await get_real_llm_or_skip()
    graph.mcp_hub = None
    settings = SimpleNamespace(react_max_tool_calls=max_calls, react_token_budget=0, react_max_reflections=0)
    with patch("geo_copilot.orchestrator.nodes.gis_agent.run", new=AsyncMock(side_effect=_gis_simulado())), \
         patch.object(agent_loop, "get_settings", return_value=settings), plazo_turno(plazo):
        result = await agent_loop.run(graph, {"query": PREGUNTA, "session_id": ""})
    print("\nTRAZA:", [(d["kind"], d.get("detail", "")[:90]) for d in result["decision_trace"]])
    print("RESPUESTA:", result["final_response"])
    return result, graph


def _cifras(texto: str) -> set[int]:
    return {int(n) for n in re.findall(r"\b\d+\b", texto)}


@pytest.mark.asyncio
async def test_llm_al_tope_de_llamadas_responde_con_lo_consultado():
    result, _ = await _turno(max_calls=2, plazo=None)
    respuesta = result["final_response"]
    kinds = [d["kind"] for d in result["decision_trace"]]
    assert kinds[-2:] == ["error", "final"], "el modelo no respondió al tope"
    assert "Alcancé el límite" not in respuesta
    consultados = set(CONTEOS[:2])
    assert consultados <= _cifras(respuesta), "faltan las cifras que sí se consultaron"
    assert not (_cifras(respuesta) & set(CONTEOS[2:])), "inventó cifras que no consultó"


@pytest.mark.asyncio
async def test_llm_sin_tiempo_responde_antes_de_que_venza_el_turno():
    # un plazo corto (el mini da un paso en ~1–2 s): no caben las cuatro consultas más la respuesta
    result, _ = await _turno(max_calls=20, plazo=8)
    respuesta = result["final_response"]
    trace = result["decision_trace"]
    hechas = sum(d["kind"] == "tool_result" for d in trace)
    assert hechas < len(CONTEOS) and trace[-1]["kind"] == "final", "el turno no cerró con respuesta"
    assert "sin tiempo" in trace[-2]["detail"]
    assert set(CONTEOS[:hechas]) <= _cifras(respuesta), "faltan las cifras que sí se consultaron"
    assert not (_cifras(respuesta) & set(CONTEOS[hechas:])), "inventó cifras que no consultó"
