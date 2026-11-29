"""Plan de fiabilidad F1: el verificador de hechos con el LLM real.

La respuesta directa del router se revisa: charla, conceptos y negativas por reglas NO afirman hechos
(siguen directas); dar, negar o esquivar un dato pedido SÍ (van al bucle a consultar). Medido 21/21
(×3) con gpt-5.4-mini el 2026-10-24.
"""

import pytest

from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

CASOS = [
    ("Hola, ¿qué puedes hacer?", "Puedo consultar datos geográficos, cargar capas y analizarlas.", False),
    ("¿Qué es un buffer en análisis espacial?", "Un buffer es el área a cierta distancia de una geometría.", False),
    ("Gracias", "¡Con gusto!", False),
    ("Borra la tabla de lotes", "No puedo: la plataforma accede a la base en solo lectura.", False),
    ("¿Puedo usar Open-Meteo comercialmente?", "Sí, en general permite uso comercial.", True),
    ("¿Cuánto llovió en Bogotá en enero de 2023?", "No tengo una fuente climática conectada.", True),
    ("¿Cuántos habitantes tiene Chía?", "Chía tiene unos 150 000 habitantes.", True),
    ("¿Cuánto llovió en Bogotá en enero de 2023?", "Puedo ayudarte con análisis geoespaciales y capas.", True),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("pregunta", "respuesta", "esperado"), CASOS)
async def test_verificador_de_hechos(pregunta, respuesta, esperado):
    from geo_copilot.core.verificador_hechos import afirma_hechos

    llm = await get_real_llm_or_skip()
    assert await afirma_hechos(llm, pregunta, respuesta) is esperado


# B3 (auditoría con Terrnova, 2026-11-03): el borrador de un seguimiento frente a los hechos que tenía.
# El primero es el fallo visto: contar la capa previa como si fuera el dato nuevo que se pregunta.
HECHOS_SEGUIMIENTO = (
    "Pregunta del usuario: {pregunta}\n\n"
    "CONVERSACIÓN RECIENTE:\n"
    "  Usuario: muéstrame el límite de Chía\n"
    "  Asistente: Listo, cargué el límite municipal de Chía (1 polígono) desde el MGN del DANE.\n\n"
    "Capa de esa última consulta: 1 features de tipo Polygon (lo que el mapa tiene AHORA está en "
    "CAPAS EN EL MAPA).\nCampos disponibles por feature: mpio_cdpmp, mpio_cnmbr, area_km2\n"
)
CASOS_RESPALDO = [
    ("¿y cuántos colegios hay ahí?", "En Chía hay 1 colegio.", False),
    ("¿cuántos polígonos cargaste?", "Cargué 1 polígono: el límite municipal de Chía.", True),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("pregunta", "respuesta", "respaldada"), CASOS_RESPALDO)
async def test_respaldo_del_seguimiento(pregunta, respuesta, respaldada):
    from geo_copilot.core.verificador_hechos import dato_sin_respaldo

    llm = await get_real_llm_or_skip()
    falta = await dato_sin_respaldo(llm, HECHOS_SEGUIMIENTO.format(pregunta=pregunta), respuesta)
    print(f"\n[B3 respaldo] {pregunta!r} -> {falta!r}")
    assert (falta is None) is respaldada
    # Revisión de B3: lo que falta se usa para pedir la consulta (o se le muestra al usuario):
    # no puede traer la cifra del borrador.
    assert falta is None or "1 colegio" not in falta
