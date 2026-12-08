"""imagery_forest_check: teselas de 10°, hectáreas por fila y el cruce de las tres fuentes (sin red)."""

import numpy as np
import pytest
from imagery_mcp import bosque, bosque_chequeo, lienzo, tools_bosque
from imagery_mcp.config import Limits
from rasterio.transform import from_origin


def caja(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def test_nombres_de_tesela_cruzan_el_ecuador():
    teselas = bosque._teselas_10((-70.5, -0.5, -69.5, 0.5))
    assert sorted(bosque.nombre_hansen(*t) for t in teselas) == ["00N_070W", "00N_080W", "10N_070W", "10N_080W"]
    assert sorted(bosque.nombre_tmf(*t) for t in teselas) == ["N0_W70", "N0_W80", "N10_W70", "N10_W80"]
    assert [bosque.nombre_hansen(*t) for t in bosque._teselas_10((-74.06, 4.83, -74.03, 4.86))] == ["10N_080W"]


def test_ha_por_pixel_se_encoge_con_la_latitud():
    ecuador = bosque.ha_por_pixel(from_origin(-74, 0.001, bosque.PASO, bosque.PASO), 1)[0, 0]
    assert ecuador == pytest.approx(0.0086, rel=0.02)   # ~9,3 m × 9,2 m
    lejos = bosque.ha_por_pixel(from_origin(-74, 60.001, bosque.PASO, bosque.PASO), 1)[0, 0]
    assert lejos == pytest.approx(ecuador / 2, rel=0.02)


def _capas(n=40):
    """Bosque JRC en la mitad izquierda; Hansen con dosel 80 % en todo, pérdida 2019 en la fila 0 y 2022
    en la fila 1 (columnas izquierdas); TMF húmedo en la izquierda y deforestado en 2022 en la fila 1."""
    jrc = np.zeros((n, n), "uint8")
    jrc[:, : n // 2] = 1
    dosel = np.full((n, n), 80, "uint8")
    perdida = np.zeros((n, n), "uint8")
    perdida[0, : n // 2], perdida[1, : n // 2], perdida[2, n // 2:] = 19, 22, 23
    tmf = np.where(jrc == 1, 1, 6).astype("uint8")
    defo = np.zeros((n, n), "uint16")
    defo[1, : n // 2] = 2022
    return {"transform": from_origin(-74.0, 4.0, bosque.PASO, bosque.PASO), "alto": n, "ancho": n, "jrc": jrc,
            "dosel2000": dosel, "perdida": perdida, "tmf2020": tmf, "tmf_defo": defo, "tmf_degr": np.zeros((n, n), "uint16")}


@pytest.fixture
def falso(monkeypatch, tmp_path):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    capas = _capas()
    monkeypatch.setattr(bosque, "leer_todo", lambda bbox: capas)
    return capas


def test_cruce_de_fuentes(falso):
    r = bosque_chequeo.run_forest_check(caja(-74.0, 3.9967, -73.9967, 4.0), Limits())
    px = bosque.ha_por_pixel(falso["transform"], 1)[0, 0]
    h = r["hansen"]
    assert h["bosque_2000_ha"] == pytest.approx(1600 * px, rel=0.01)
    assert h["bosque_al_corte_ha"] == pytest.approx(1580 * px, rel=0.01)   # la pérdida de 2019 no cuenta
    assert set(h["perdida_despues_del_corte_ha_por_anio"]) == {"2022", "2023"}
    assert h["perdida_despues_del_corte_ha_por_anio"]["2022"] == pytest.approx(20 * px, rel=0.01)
    assert r["jrc_gfc2020"]["bosque_2020_ha"] == pytest.approx(800 * px, rel=0.01)
    assert r["jrc_gfc2020"]["acuerdo_con_hansen"]["solo_hansen_ha"] == pytest.approx(800 * px, rel=0.01)
    assert r["jrc_gfc2020"]["acuerdo_con_hansen"]["solo_jrc_ha"] == pytest.approx(20 * px, rel=0.01)
    assert r["tmf"]["deforestacion_despues_del_corte_ha_por_anio"] == {"2022": pytest.approx(20 * px, rel=0.01)}
    assert r["fuera_de_cobertura"] == [] and "veredicto" in r["no_es"]
    assert {"jrc_gfc2020", "hansen", "tmf"} <= set(r["fuentes"])


def test_fuera_del_tropico_humedo_lo_dice(falso):
    falso.update(tmf2020=None, tmf_defo=None, tmf_degr=None)
    r = bosque_chequeo.run_forest_check(caja(-74.0, 3.9967, -73.9967, 4.0), Limits())
    assert r["tmf"] is None and r["fuera_de_cobertura"] == ["tmf"]
    assert r["hansen"]["bosque_al_corte_ha"] > 0


def test_mapa_distingue_perdida_dentro_y_fuera_del_bosque_jrc(falso):
    c = falso
    dentro = np.ones((40, 40), bool)
    h = bosque_chequeo._hansen(c, dentro, np.ones((40, 40)), 2020, 10)
    m = bosque_chequeo._mapa(dentro, dentro & (c["jrc"] == 1), h, 2020)
    assert m[1, 0] == bosque_chequeo.PERDIDA_EN_BOSQUE
    assert m[2, 39] == bosque_chequeo.PERDIDA_FUERA_DE_JRC
    assert m[5, 0] == bosque_chequeo.BOSQUE_SIN_PERDIDA and np.isnan(m[5, 39])


@pytest.mark.parametrize("fecha", ["2026-01-01", "1999-12-31", "ayer"])
def test_fecha_de_corte_invalida(falso, fecha):
    from imagery_mcp.engine import ImageryError

    with pytest.raises(ImageryError):
        bosque_chequeo.run_forest_check(caja(-74.0, 3.9967, -73.9967, 4.0), Limits(), cutoff_date=fecha)


def test_fuente_caida_se_declara_y_las_otras_siguen(falso):
    falso.update(jrc=None, errores={"jrc": "CURL error: Operation timed out"})
    r = bosque_chequeo.run_forest_check(caja(-74.0, 3.9967, -73.9967, 4.0), Limits())
    assert r["jrc_gfc2020"] is None and "jrc" in r["fuentes_no_disponibles"]
    assert "jrc_gfc2020" not in r["fuera_de_cobertura"]       # caída ≠ fuera de cobertura
    assert r["hansen"]["bosque_al_corte_ha"] > 0 and r["tmf"] is not None


def test_todas_caidas_es_error(falso):
    from imagery_mcp.engine import ImageryError

    falso.update(jrc=None, dosel2000=None, perdida=None, tmf2020=None, errores={"jrc": "x", "dosel2000": "y"})
    with pytest.raises(ImageryError, match="ninguna fuente"):
        bosque_chequeo.run_forest_check(caja(-74.0, 3.9967, -73.9967, 4.0), Limits())


def test_espejo_caido_usa_el_original(monkeypatch):
    from imagery_mcp.engine import ImageryError

    vistos = []

    def leer(url, tr, alto, ancho):
        vistos.append(url)
        if "source.coop" in url:
            raise ImageryError("espejo caído")
        return np.ones((alto, ancho), "uint8")

    monkeypatch.setattr(bosque, "leer_en_rejilla", leer)
    out = bosque.leer_primera(bosque.JRC_GFC, None, 2, 2)
    assert out.sum() == 4 and len(vistos) == 2 and "jeodpp" in vistos[1]


def test_zona_demasiado_grande(falso):
    from imagery_mcp.engine import ImageryError

    with pytest.raises(ImageryError, match="de lado"):
        bosque_chequeo.run_forest_check(caja(-75.0, 2.0, -73.0, 3.0), Limits())


def test_la_leyenda_de_clases_trae_colores_para_la_app():
    """El mapa mostraba la capa de bosque sin explicar sus colores: la app lee `legend.clases`."""
    from imagery_mcp import lienzo

    ley = lienzo.leyenda_categorias("bosque", [{"label": "bosque", "index": 2}, {"label": "pérdida", "index": 3}])
    assert ley["clases"] == [{"valor": 2, "etiqueta": "bosque", "color": "#2ca02c"},
                             {"valor": 3, "etiqueta": "pérdida", "color": "#d62728"}]
    assert ley["items"][0]["color"] == "#2ca02c" and ley["type"] == "categories"


def test_la_perdida_que_cuenta_para_la_eudr_es_la_de_dentro_del_bosque_jrc(falso):
    """Hansen solo confunde plantaciones con bosque (piloto: Puerto Wilches, 142 ha de «pérdida» en palma
    con 2,8 ha de bosque JRC): la pérdida fuera del bosque de referencia (2023, columnas derechas) no entra."""
    r = bosque_chequeo.run_forest_check(caja(-74.0, 3.9967, -73.9967, 4.0), Limits())
    px = bosque.ha_por_pixel(falso["transform"], 1)[0, 0]
    j = r["jrc_gfc2020"]
    assert j["perdida_hansen_despues_del_corte_en_este_bosque_ha_por_anio"] == {"2022": pytest.approx(20 * px, rel=0.01)}
    assert j["deforestacion_tmf_despues_del_corte_en_este_bosque_ha_por_anio"] == {"2022": pytest.approx(20 * px, rel=0.01)}
    filas = {f["indicador"]: f["ha"] for f in tools_bosque._filas(r)}
    assert filas["pérdida Hansen después del corte DENTRO de ese bosque"] == pytest.approx(20 * px, abs=0.01)
