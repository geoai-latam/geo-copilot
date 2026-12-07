"""Los topes de UN turno del bucle ReAct: el de llamadas/tokens (circuit-breaker) y el reloj del turno.

Un turno tiene dos cortes duros: el circuit-breaker (``REACT_MAX_TOOL_CALLS`` / ``react_token_budget``)
y el ``wait_for`` que lo envuelve (``total_execution_timeout``, fijado con ``llm_client.plazo_turno``).
Antes, el primero tiraba lo consultado («Alcancé el límite…») y el segundo cancelaba la tarea sin
respuesta («excedió el tiempo máximo…»). Ahora el bucle se detiene ANTES de que venza el reloj y, en
ambos casos, el modelo responde UNA vez más, ya sin herramientas, con lo que ellas reportaron
(auditoría con Terrnova, 2026-11-03).
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

from geo_copilot.core.llm_client import MARGEN_PLAZO_S, LLMMessage, segundos_del_turno
from geo_copilot.core.logging import get_logger
from geo_copilot.orchestrator import traza
from geo_copilot.platform.capabilities import ANSWER_TOOL

if TYPE_CHECKING:
    from geo_copilot.orchestrator.nodes.bucle_react import BucleReAct

logger = get_logger(__name__)


def sin_tiempo_para_otro_paso(ultimo_paso_s: float) -> str | None:
    """Por qué no cabe otro paso en el plazo del turno, o None si cabe (o el turno no tiene plazo).

    Otro paso tardará lo que tardó el último (la misma estimación que `llm_client` usa para decidir
    un reintento) y luego hace falta la llamada que responde con lo consultado, que se estima igual,
    más el margen con que el cliente LLM cierra el turno."""
    restante = segundos_del_turno()
    if restante is None or restante >= 2 * ultimo_paso_s + MARGEN_PLAZO_S:
        return None
    # sin los segundos: este motivo puede llegar al usuario en el cierre honesto (van en la traza)
    return "el turno se queda sin tiempo"


async def correr(bucle: BucleReAct) -> None:
    """Los pasos del turno hasta `answer`, el circuit-breaker o el reloj; luego, si hace falta,
    la respuesta con lo consultado."""
    while not bucle.breaker.tripped:
        t0, espera0 = time.monotonic(), _espera_humana_s()
        if not await bucle.paso():
            break
        # lo que el paso esperó a una persona (una aprobación) no predice lo que tardará el siguiente:
        # con ~3 min de espera para elegir una capa de ArcGIS, el turno se cerraba «sin tiempo» con la
        # mitad de lo pedido sin consultar (demo 2026-12-05, acto 3); el plazo ya reserva esa espera
        computo_s = max(0.0, time.monotonic() - t0 - (_espera_humana_s() - espera0))
        if motivo := sin_tiempo_para_otro_paso(computo_s):
            bucle.motivo_tope = motivo
            break
    await responder_al_tope(bucle)


def _espera_humana_s() -> float:
    """Los segundos que el turno lleva esperando a una persona (0 fuera de un turno observado)."""
    from geo_copilot.platform.observabilidad import espera_del_turno

    espera = espera_del_turno()
    return espera.segundos if espera is not None else 0.0


def nota_del_tope(motivo: str) -> str:
    """La nota interna de la última llamada. Sin herramientas no hay `calcular`, y el esquema de
    `answer` pide que toda cifra derivada salga de ahí: una suma de memoria llegaría al usuario sin juez
    (revisión 2026-11-29). El hecho de que no hay con qué calcular va en la nota."""
    return (f"NOTA INTERNA (el usuario no la ve): se alcanzó el tope de este turno ({motivo}); ya no puedes "
            f"llamar herramientas. Responde ahora con `{ANSWER_TOOL}` usando solo lo que reportaron las "
            "herramientas de este turno, y di con claridad qué parte de la pregunta quedó sin consultar. Da "
            "las cifras tal como las reportaron las herramientas; no des sumas, totales, diferencias, "
            "promedios ni porcentajes que no hayas obtenido antes con `calcular`: di que quedaron sin calcular.")


def _texto_de(response: Any) -> str:
    """El texto de la respuesta: el de `answer` si el modelo la llamó, si no su contenido en prosa."""
    texto = (response.content or "").strip()
    for tc in response.tool_calls or []:
        call = (tc.get("function") or {}) if isinstance(tc, dict) else {}
        if call.get("name") == ANSWER_TOOL:
            try:
                texto = str((json.loads(call.get("arguments") or "{}") or {}).get("text") or "").strip()
            except (ValueError, TypeError, AttributeError):
                texto = ""
    return texto


async def responder_al_tope(bucle: BucleReAct) -> None:
    """Si el turno se cortó sin respuesta, el modelo responde UNA vez más, solo con `answer`, usando
    lo que reportaron las herramientas. Si falla aquí, queda el cierre honesto de `cierre`.

    No pasa por el juez composicional (a diferencia de `_cerrar`): ya no quedan herramientas ni
    tiempo para seguir trabajando, y la nota pide decir qué quedó sin consultar. Tampoco se hace si
    el corte fue el presupuesto de tokens declarado: otra llamada lo excedería."""
    motivo = bucle.motivo_del_tope()
    if bucle.final_text is not None or motivo is None or bucle.llm is None or bucle.breaker.tokens_agotados:
        return
    from geo_copilot.platform.capabilities import answer_schema

    bucle.messages.append(LLMMessage(role="system", content=nota_del_tope(motivo)))
    session_id = bucle.state.get("session_id") or ""
    id_pensar, t0 = traza.nuevo_id("pensar"), time.monotonic()
    titulo = "Respondiendo con lo consultado"
    restante = segundos_del_turno()
    detalle = motivo + (f" (quedan ~{max(0, int(restante))} s)" if restante is not None else "")
    await traza.emitir(session_id, id=id_pensar, tipo="pensar", estado="en_curso", titulo=titulo, detalle=detalle)
    try:
        # solo `answer`: algunos proveedores exigen `tools` si la conversación trae tool calls
        response = await bucle.llm.chat(bucle.messages, tools=[answer_schema()])
    except Exception as exc:  # sin respuesta del modelo queda el cierre honesto (con su traza)
        logger.exception("[agent_loop] respuesta al tope falló: %s", exc)
        await traza.emitir(session_id, id=id_pensar, tipo="pensar", estado="fallo", titulo=titulo,
                           detalle="el modelo no respondió", ms=int((time.monotonic() - t0) * 1000))
        return
    tokens = (response.usage or {}).get("total_tokens")
    bucle.breaker.record_tokens(tokens if isinstance(tokens, int) else 0)
    texto = _texto_de(response)
    await traza.emitir(session_id, id=id_pensar, tipo="pensar", estado="ok" if texto else "fallo", titulo=titulo,
                       detalle=detalle, ms=int((time.monotonic() - t0) * 1000))
    if texto:  # la traza guarda el tope y, después, la respuesta con lo consultado
        bucle.trace.record_error(bucle.step, motivo)
        bucle.final_text = texto
        bucle.trace.record_final(bucle.step, texto)
