"""La observación de una capa VECTORIAL de un MCP le dice al LLM que quedó en el mapa, aunque el
sobre del servidor sea largo.

Auditoría en navegador con Terranova (2026-11-03): el sobre `rt/1` (datos, procedencia, licencia)
iba primero y pasaba del tope; el recorte se llevaba «capas» y el agente respondía «no pude
pintarlas en el mapa» con la capa ya dibujada.
"""

from __future__ import annotations

from types import SimpleNamespace

from geo_copilot.platform.mcp.materializar import _observacion

_CAPA = {"id": "ds_cccccccccccccccc", "name": "Sedes de salud de Chía", "feature_count": 60}


def _sobre_largo() -> dict:
    """Un sobre `rt/1` como los de Terranova: los hechos solos ya pasan del tope de la observación."""
    filas = [{"nombre_sede": f"Sede {i}", "direccion": f"Calle {i} # {i}-{i}", "naturaleza": "Privada"}
             for i in range(60)]
    return {"contrato": "rt/1", "estado": "encontrado", "datos": filas,
            "procedencia": [{"fuente_id": "minsalud.reps.sedes", "cita": "MinSalud, REPS. " * 20,
                             "licencia": {"spdx": "CC-BY-SA-4.0"}}]}


def test_la_capa_vectorial_queda_dicha_en_el_mapa_aunque_los_hechos_pasen_del_tope():
    texto = _observacion(SimpleNamespace(id="tn_salud"), {"facts": _sobre_largo()}, [_CAPA], None,
                         {"geojson": None}, [])
    assert "RECORTADO" in texto  # el sobre no cabe entero…
    assert _CAPA["id"] in texto and "añadida al mapa del usuario" in texto  # …pero la capa se ve
    assert "no_se_pudo_pintar" not in texto


def test_sin_capa_no_se_afirma_que_quedo_en_el_mapa():
    texto = _observacion(SimpleNamespace(id="tn_salud"), {"facts": _sobre_largo()}, [], None, {}, [],
                         [{"capa": "x", "causa": "ValueError: geometría inválida"}])
    assert "añadida al mapa" not in texto
    assert "NO quedó ninguna capa nueva en el mapa" in texto  # el fallo también va antes del recorte


def test_con_dos_capas_solo_la_primera_se_da_por_dibujada():
    """`_delta_de_capas` solo deja la primera como `result_layer_ref`: la segunda no está en el mapa."""
    otra = {"id": "ds_dddddddddddddddd", "name": "Otra capa", "feature_count": 3}
    texto = _observacion(SimpleNamespace(id="tn_salud"), {"facts": {}}, [_CAPA, otra], None, {}, [])
    assert texto.count("añadida al mapa del usuario") == 1
    assert texto.index("añadida al mapa") < texto.index(otra["id"])
    assert "NO dibujada en el mapa" in texto.split(otra["id"], 1)[1]
