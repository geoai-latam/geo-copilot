"""Juicios cortos sobre un BORRADOR de respuesta escrito sin consultar nada; los decide el LLM, sin
listas de palabras.

- `afirma_hechos` (plan de fiabilidad F1): ¿la respuesta directa del router afirma hechos del mundo? El
  router puede contestar él mismo (`direct_response`); una sola señal dentro de su prompt de ~23 k
  caracteres no bastaba: con la licencia de Open-Meteo marcaba «no requiere fuente» y respondía, falso,
  que se puede usar comercialmente.
- `dato_sin_respaldo` (B3): ¿el borrador de un SEGUIMIENTO da un dato que no está en sus hechos?

Si el juicio falla, se conserva el camino de siempre (fail-open) y el fallo se cuenta en
`geo_juicio_fallos_total{juicio}`: un filtro del proveedor que lo bloquee no lo apaga en silencio.
"""

from __future__ import annotations

from typing import Any

from geo_copilot.core.llm_client import LLMMessage
from geo_copilot.core.logging import get_logger
from geo_copilot.prompts import cargar_prompt

logger = get_logger("geo_copilot.core.verificador_hechos")

_PROMPT = cargar_prompt("verificador_hechos")
_ESQUEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pide_dato": {"type": "boolean"},
        "afirma_hechos": {"type": "boolean"},
        "motivo": {"type": "string", "description": "Una frase: qué hecho afirma, o por qué no afirma ninguno."},
    },
    "required": ["pide_dato", "afirma_hechos", "motivo"],
    "additionalProperties": False,
}


async def afirma_hechos(llm: Any, query: str, respuesta: str) -> bool:
    """True si la pregunta pide un dato del mundo o el borrador afirma hechos que deberían salir de una
    fuente.

    Ante un fallo del LLM devuelve False: se conserva el camino de siempre (la respuesta directa) en vez
    de inventar un juicio."""
    if llm is None or not (respuesta or "").strip():
        return False
    from geo_copilot.core.structured_output import structured_call

    try:
        r = await structured_call(
            llm,
            [LLMMessage(role="user", content=_PROMPT.format(query=query, respuesta=respuesta))],
            name="verificar",
            description="Reporta si la respuesta afirma hechos del mundo que deberían salir de una fuente.",
            parameters=_ESQUEMA,
            max_tokens=300,
        )
    except Exception as exc:  # noqa: BLE001 — sin juicio, el camino de siempre
        logger.warning(f"[verificador_hechos] sin juicio ({type(exc).__name__}); se conserva la respuesta directa")
        _contar_fallo("afirma_hechos")
        return False
    logger.info(f"[verificador_hechos] pide_dato={r.get('pide_dato')} afirma_hechos={r.get('afirma_hechos')} · "
                f"{str(r.get('motivo', ''))[:160]}")
    # Dos preguntas simples rinden más que una compuesta: con «Puedo ayudarte con capas» ante «¿cuánto
    # llovió?» el modelo no veía que esquivaba el dato (0/5); la pregunta sí lo pide.
    return bool(r.get("pide_dato") or r.get("afirma_hechos"))


def _contar_fallo(juicio: str) -> None:
    from geo_copilot.platform import observabilidad

    observabilidad.registrar_juicio_fallo(juicio)


# Instrucciones (sistema) y datos (usuario) en mensajes aparte, como el seguimiento (V5 EH.6): juntos en un
# solo mensaje de usuario, el filtro de contenido del proveedor (Prompt Shields) los marcó como «jailbreak».
_PROMPT_RESPALDO = cargar_prompt("verificador_respaldo")
_DATOS_RESPALDO = cargar_prompt("verificador_respaldo_datos")
_ESQUEMA_RESPALDO: dict[str, Any] = {
    "type": "object",
    "properties": {
        "respaldada": {"type": "boolean"},
        # Revisión de B3: con «qué dato da la respuesta…» el modelo citaba la cifra inventada («afirma
        # '1 colegio'»), y esa cifra llegaba al usuario («hay que calcularlo (…1 colegio…)») o al bucle
        # como lectura previa. Se pide el dato a buscar, dicho desde la pregunta, como el `motivo` de FH.4.
        "que_consultar": {"type": "string",
                          "description": "Si no está respaldada: el dato que hay que consultar o calcular para "
                                         "responder la pregunta, dicho como algo a buscar (qué, de qué lugar, "
                                         "de cuándo), SIN copiar ninguna cifra ni afirmación de la RESPUESTA: "
                                         "puede ser falsa. Vacío si lo está."},
    },
    "required": ["respaldada", "que_consultar"],
    "additionalProperties": False,
}


async def dato_sin_respaldo(llm: Any, hechos: str, respuesta: str) -> str | None:
    """El dato que el borrador de un SEGUIMIENTO afirma sin que esté en los hechos que se le dieron
    (None si todo lo que afirma está escrito ahí).

    B3 (auditoría con Terrnova, 2026-11-03): el seguimiento escribe solo texto y se vigilaba a sí mismo
    («toda cifra tiene que estar escrita arriba»); ante una pregunta que pedía un dato nuevo contestó
    una cifra que no estaba en sus hechos, sin llamar ninguna herramienta. Aquí un juicio aparte, como
    el de la respuesta directa del router, lo decide el LLM viendo los hechos y el borrador.

    Ante un fallo del LLM devuelve None: se conserva el camino de siempre, como `afirma_hechos`."""
    if llm is None or not (respuesta or "").strip():
        return None
    from geo_copilot.core.structured_output import structured_call

    try:
        r = await structured_call(
            llm,
            [LLMMessage(role="system", content=_PROMPT_RESPALDO),
             LLMMessage(role="user", content=_DATOS_RESPALDO.format(hechos=hechos, respuesta=respuesta))],
            name="verificar_respaldo",
            description="Reporta si cada dato que da la respuesta está escrito en los hechos.",
            parameters=_ESQUEMA_RESPALDO,
            max_tokens=300,
        )
    except Exception as exc:  # noqa: BLE001 — sin juicio, el camino de siempre
        logger.warning(f"[verificador_hechos] respaldo sin juicio ({type(exc).__name__}); se conserva el seguimiento")
        _contar_fallo("dato_sin_respaldo")
        return None
    falta = str(r.get("que_consultar") or "").strip()
    logger.info(f"[verificador_hechos] respaldada={r.get('respaldada')} · {falta[:160]}")
    if r.get("respaldada") is not False:
        return None
    return falta or "consultar el dato que la respuesta daba sin estar en los hechos"
