"""Un resultado rt/1 sin capa que no cabe en la observación: el tope se reparte, no se corta la cola.

Demo 2026-12-05, acto 1 (Calle 35 # 6-29, Bogotá): `pot_en_punto` de Terrnova trae 13 capas del POT
y 22 avisos. Con el corte por el final, la observación (3 000 caracteres) era casi toda avisos: el
agente no vio `datos.patrimonio` y respondió que el inmueble no tenía declaratoria, cuando es un Bien
de Interés Cultural (Conservación Tipológica, ficha 008103-002-09) en el sector La Merced.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp import ejecucion, referencias
from geo_copilot.platform.mcp.observacion_tope import acortar_lo_mas_pesado, repartir, sin_nulos

_CAMPOS_VACIOS = {f"campo_{i}": None for i in range(20)}  # rt/1 repite por fila los campos sin dato


def _pot_en_punto() -> dict:
    norma = [{"id_elemento": i, "capa": f"capa {i}", **_CAMPOS_VACIOS,
              "normativa": "En el marco del Decreto 555 del 29 de diciembre de 2021 - " * 3} for i in range(3)]
    return {
        "contrato": "rt/1", "estado": "encontrado",
        "datos": {
            "municipio": {"municipio_divipola": "11001", "municipio": "BOGOTÁ, D.C."},
            "capas_consultadas": ["tratamiento_urbanistico", "norma_complementaria", "patrimonio"],
            "tratamiento_urbanistico": {"tratamiento": "Conservación", "altura_maxima": "5"},
            "norma_complementaria": {"estado": "encontrado", "elementos": norma},
            "patrimonio": {"estado": "encontrado", "total": 2, "elementos": [
                {"elemento": "bien de interés cultural", "categoria_intervencion_significado":
                 "Conservación Tipológica", "ficha": "008103-002-09", "numero_acto": "606", **_CAMPOS_VACIOS},
                {"elemento": "sector de interés urbanístico", "nombre": "La Merced", **_CAMPOS_VACIOS},
            ]},
        },
        "avisos": [f"capa {i}: Sale de la copia de Terrnova del 2026-11-29, no de la fuente en vivo. " * 2
                   for i in range(22)],
        "errores": [],
        "procedencia": [{"fuente_id": f"sdp.capa_{i}", "cita": "Fuente: SDP, POT Decreto 555 de 2021. " * 3}
                        for i in range(12)],
    }


def _observacion(monkeypatch, tope: int) -> str:
    monkeypatch.setattr(referencias, "_max_obs", lambda: tope)
    monkeypatch.setattr(ejecucion, "_max_obs", lambda: tope)
    return ejecucion._resultado_g0(SimpleNamespace(id="tn_territorio"), _pot_en_punto(), []).observation


def test_el_caso_no_cabia_y_el_patrimonio_quedaba_en_la_cola():
    sobre = _pot_en_punto()
    assert len(json.dumps(sobre, ensure_ascii=False)) > 6000  # el caso: no cabe ni con el tope nuevo


@pytest.mark.parametrize("tope", [3000, 6000])
def test_el_patrimonio_llega_al_llm_aunque_el_resultado_no_quepa(monkeypatch, tope):
    texto = _observacion(monkeypatch, tope)
    assert len(texto) <= tope and "RECORTADO" not in texto
    obs = json.loads(texto.split(": ", 1)[1])  # JSON entero: no hay filas ni cadenas cortadas
    assert set(obs["datos"]) == set(_pot_en_punto()["datos"])  # todas las capas consultadas
    assert "008103-002-09" in texto  # el BIC
    assert "campo_0" not in texto  # los campos vacíos no se comen el tope
    assert obs.get("avisos_omitidos", 0) + len(obs.get("avisos", [])) == 22  # lo que no entra se cuenta


def test_con_el_tope_por_defecto_se_ven_el_bic_y_el_sector(monkeypatch):
    texto = _observacion(monkeypatch, referencias._MAX_OBS)
    assert "008103-002-09" in texto and "La Merced" in texto


def test_se_acorta_primero_la_lista_que_mas_pesa():
    datos = sin_nulos(_pot_en_punto()["datos"])
    entero = len(json.dumps(datos, ensure_ascii=False))
    acortados = acortar_lo_mas_pesado(datos, entero - 200)
    assert acortados is not None
    assert len(acortados["patrimonio"]["elementos"]) == 2  # el patrimonio, intacto
    assert "NO viste" in acortados["norma_complementaria"]["elementos"][-1]  # la norma, acortada y dicho


def test_los_datos_enteros_antes_que_los_avisos():
    sobre = sin_nulos(_pot_en_punto())
    tope = len(json.dumps({"estado": "encontrado", "datos": sobre["datos"]}, ensure_ascii=False)) + 50
    salida = repartir(sobre, tope)
    assert salida is not None and salida["datos"] == sobre["datos"]  # nada acortado
    assert salida["avisos_omitidos"] == 22 - len(salida.get("avisos", []))


def test_sin_datos_no_hay_reparto():
    assert repartir({"estado": "encontrado", "mensaje": "x" * 9000}, 3000) is None


# Auditoría 2026-12-06: el reparto volvía a serializarlo todo por cada intento (cuadrático: 5 000 filas,
# 15 s con el servidor parado) y no veía las listas dentro de otras listas (volvía None → corte por la
# cola, que perdía claves de `datos`).


def _filas(n: int) -> list[dict]:
    return [{"id": i, "nombre": f"predio {i}", "area_m2": 1000.5 + i} for i in range(n)]


def test_5000_filas_se_reparten_sin_parar_el_servidor():
    import time

    sobre = {"estado": "encontrado", "datos": {"elementos": _filas(5000), "resumen": {"total": 5000}}}
    t0 = time.perf_counter()
    salida = repartir(sobre, 6000)
    assert time.perf_counter() - t0 < 1.0
    assert salida is not None and len(json.dumps(salida, ensure_ascii=False)) <= 6000
    assert salida["datos"]["resumen"] == {"total": 5000}
    vistas = len(salida["datos"]["elementos"]) - 1
    assert salida["datos"]["elementos"][-1].startswith(f"…y {5000 - vistas} elementos más")


def test_las_filas_dentro_de_otra_lista_tambien_se_acortan_y_no_se_pierde_ninguna_clave():
    sobre = {"estado": "encontrado",
             "datos": {"capas": [{"nombre": "lotes", "filas": _filas(500)}], "patrimonio": {"bic": "008103"}}}
    salida = repartir(sobre, 3000)
    assert salida is not None and len(json.dumps(salida, ensure_ascii=False)) <= 3000
    assert salida["datos"]["patrimonio"] == {"bic": "008103"}  # antes se perdía con el corte por la cola
    filas = salida["datos"]["capas"][0]["filas"]
    assert "NO viste" in filas[-1] and len(filas) > 2


def test_se_acortan_las_filas_de_cada_capa_antes_que_la_lista_de_capas():
    capas = [{"nombre": f"capa {c}", "filas": _filas(100)} for c in range(3)]
    salida = repartir({"estado": "encontrado", "datos": {"capas": capas}}, 4000)
    assert salida is not None
    assert [c["nombre"] for c in salida["datos"]["capas"]] == ["capa 0", "capa 1", "capa 2"]


@pytest.mark.parametrize("datos", [[_filas(400)], [f"municipio {i}" for i in range(3000)]])
def test_listas_de_listas_y_de_valores_sueltos_tambien_caben(datos):
    salida = repartir({"estado": "encontrado", "datos": datos}, 3000)
    assert salida is not None and len(json.dumps(salida, ensure_ascii=False)) <= 3000
    assert "NO viste" in json.dumps(salida, ensure_ascii=False)
