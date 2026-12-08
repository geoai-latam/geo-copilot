"""imagery-mcp: inundación por radar Sentinel-1 (`imagery_flood_sar`). Offline."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from imagery_mcp import engine, inundacion, lienzo, tools_inundacion
from imagery_mcp.config import Limits
from rasterio.transform import from_origin

# cubre la rejilla falsa (_TR: 400 × 400 m en UTM 18N)
AOI = {"type": "Polygon", "coordinates": [[[-75.183, 8.635], [-75.177, 8.635], [-75.177, 8.641], [-75.183, 8.641], [-75.183, 8.635]]]}
_TR = from_origin(480000, 955000, 10, 10)


def _escena(fecha, orbita=(150, "ascending")):
    return {"id": f"S1A_{fecha}", "fecha": fecha, "orbita": orbita, "vv": f"mem://{fecha}"}


def test_par_de_la_misma_orbita():
    escenas = [_escena("2021-08-20"), _escena("2021-08-25", (48, "descending")), _escena("2021-09-01"),
               _escena("2021-08-29", (48, "descending"))]
    a, d = inundacion.elegir_par(escenas, date(2021, 8, 27))
    assert (a[0]["fecha"], d[0]["fecha"]) == ("2021-08-25", "2021-08-29")   # la órbita 48 da el par más cercano
    with pytest.raises(engine.ImageryError, match="MISMA órbita"):
        inundacion.elegir_par([_escena("2021-08-20"), _escena("2021-09-01", (48, "descending"))], date(2021, 8, 27))


def test_pasada_junta_todos_sus_cortes(monkeypatch):
    norte = np.full((10, 10), np.nan, "float32")
    norte[:3] = -8.0                        # el corte norte solo toca 3 filas del área
    sur = np.full((10, 10), np.nan, "float32")
    sur[3:] = -9.0
    monkeypatch.setattr(inundacion, "leer_vv", lambda href, bbox, rejilla=None: engine.BandWindow(
        (norte if "norte" in href else sur).copy(), _TR, "EPSG:32618", bbox))
    monkeypatch.setattr(inundacion, "rejilla_de", lambda href, bbox: engine.BandWindow(
        np.full((10, 10), np.nan, "float32"), _TR, "EPSG:32618", bbox))
    cortes = [{"id": "n", "vv": "mem://norte"}, {"id": "s", "vv": "mem://sur"}]
    assert np.isfinite(inundacion.leer_pasada(cortes, (0, 0, 1, 1)).data).all()
    escenas = [_escena("2021-08-20"), {**_escena("2021-08-20"), "id": "S1A_otro_corte"}, _escena("2021-09-01")]
    antes, _ = inundacion.elegir_par(escenas, date(2021, 8, 27))
    assert len(antes) == 2


def test_prefiere_la_orbita_que_cubre_el_area():
    poca = [{**_escena("2021-08-25", (48, "descending")), "cobertura": 0.09},
            {**_escena("2021-08-29", (48, "descending")), "cobertura": 0.09}]
    toda = [{**_escena("2021-08-20"), "cobertura": 1.0}, {**_escena("2021-09-01"), "cobertura": 1.0}]
    a, d = inundacion.elegir_par(poca + toda, date(2021, 8, 27))
    assert (a[0]["fecha"], d[0]["fecha"]) == ("2021-08-20", "2021-09-01")   # más lejos en fechas, pero la ve entera
    rombo = {"type": "Polygon", "coordinates": [[[0, -1], [1, 0], [0, 1], [-1, 0], [0, -1]]]}   # huella oblicua
    assert inundacion._cobertura(rombo, (-1, -1, 1, 1)) == pytest.approx(0.5, abs=0.05)   # la caja diría 100 %


def test_sin_agua_no_se_inventa_un_umbral():
    tierra = np.random.default_rng(3).normal(-8, 2, (50, 50))   # ningún modo de agua
    umbral, criterio = inundacion._umbral(tierra, None)
    assert umbral == inundacion.UMBRAL_LITERATURA and "fuera de lo plausible" in criterio


def test_otsu_separa_agua_de_tierra():
    rng = np.random.default_rng(1)
    v = np.concatenate([rng.normal(-22, 1.5, 3000), rng.normal(-8, 2, 7000)])
    assert -19 < inundacion.otsu(v) < -12


@pytest.fixture
def radar(monkeypatch, tmp_path):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    antes = np.full((40, 40), -8.0, "float32")
    antes[:, :5] = -22.0              # río permanente
    antes[30:, 30:] = -21.0           # ciénaga que se secó
    despues = antes.copy()
    despues[30:, 30:] = -9.0
    despues[:20, 5:20] = -21.0        # inundación nueva: 20 × 15 px
    despues[25:28, 10:15] = -21.0     # agua nueva en ladera: no cuenta
    despues[32:35, 5:10] = -21.0      # «agua» nueva en una terraza 40 m sobre el cauce (HAND): no cuenta
    rng = np.random.default_rng(7)   # speckle: sin ruido, Otsu empata y el umbral queda en el borde
    antes += rng.normal(0, 0.7, antes.shape).astype("float32")
    despues += rng.normal(0, 0.7, despues.shape).astype("float32")
    pend = np.zeros((40, 40), "float32")
    pend[25:28, 10:15] = 20.0
    monkeypatch.setattr(inundacion, "buscar", lambda bbox, d0, d1: [_escena("2021-08-20"), _escena("2021-09-01")])
    monkeypatch.setattr(inundacion, "leer_vv", lambda href, bbox, rejilla=None: engine.BandWindow(
        (antes if "08-20" in href else despues).copy(), _TR, "EPSG:32618", bbox))
    monkeypatch.setattr(inundacion, "rejilla_de", lambda href, bbox: engine.BandWindow(
        np.full((40, 40), np.nan, "float32"), _TR, "EPSG:32618", bbox))
    alto = np.zeros((40, 40), "float32")
    alto[32:35, 5:10] = 40.0
    monkeypatch.setattr(inundacion.hand, "relieve_en", lambda rejilla, bbox: (pend, alto))


def test_hectareas_por_categoria(radar):
    r = inundacion.run_flood(AOI, Limits(), event_date="2021-08-27")
    assert r["ha"] == pytest.approx({"inundacion_nueva": 3.0, "agua_permanente": 2.0, "agua_que_se_retiro": 1.0},
                                    abs=0.05)
    assert r["criterio_umbral"].startswith("Otsu") and -26 <= r["umbral_agua_db"] <= -12
    assert r["px_ladera_descartados_pct"] > 0 and r["orbita"]["relativa"] == 150
    assert r["px_altos_sobre_cauce_descartados_pct"] == pytest.approx(100 * 15 / 1600, abs=0.1)
    assert "HAND" in r["metodo"]
    geo = tools_inundacion.resultado(r)
    assert [a["kind"] for a in geo["artifacts"]] == ["raster_tiles", "table"]


def test_umbral_pedido_y_fecha_invalida(radar):
    r = inundacion.run_flood(AOI, Limits(), event_date="2021-08-27", water_threshold_db=-25.0)
    assert r["ha"]["inundacion_nueva"] == 0.0 and r["criterio_umbral"] == "el pedido"
    with pytest.raises(engine.ImageryError, match="fecha"):
        inundacion.run_flood(AOI, Limits(), event_date="27/08/2021")


def test_hand_es_la_altura_sobre_el_cauce_al_que_drena():
    """Un valle en V que baja hacia el sur: el fondo es cauce (HAND 0) y la ladera sube sobre él."""
    from imagery_mcp import hand

    y, x = np.mgrid[0:120, 0:120]
    dem = (np.abs(x - 60) * 2.0 + (120 - y) * 0.2).astype("float32")   # 2 m por píxel de ladera
    alto = hand.hand(dem, 30.0, 30.0, umbral_km2=0.5)
    assert alto[100, 60] == pytest.approx(0.0, abs=0.1)
    assert alto[100, 40] == pytest.approx(40.0, abs=3.0)      # 20 px de ladera × 2 m
    assert alto[100, 40] > alto[100, 50] > alto[100, 59]


def test_hand_respeta_el_sin_dato():
    from imagery_mcp import hand

    dem = np.tile(np.linspace(50, 0, 60, dtype="float32"), (60, 1))
    dem[:10, :10] = np.nan
    alto = hand.hand(dem, 30.0, 30.0)
    assert np.isnan(alto[:10, :10]).all() and np.isfinite(alto[20:, 20:]).all()


def test_antes_despues_pendiente_y_hand_van_sobre_una_rejilla(monkeypatch):
    """Las lecturas corren a la vez: la rejilla sale de los metadatos del primer corte, no de leerlo."""
    rej = engine.BandWindow(np.full((4, 4), np.nan, "float32"), _TR, "EPSG:32618", (0, 0, 1, 1))
    vistas: list = []
    monkeypatch.setattr(inundacion, "rejilla_de", lambda href, bbox: rej)

    def leer(href, bbox, rejilla=None):
        vistas.append((href, rejilla))
        return engine.BandWindow(np.full((4, 4), -8.0, "float32"), _TR, "EPSG:32618", bbox)

    monkeypatch.setattr(inundacion, "leer_vv", leer)
    inundacion.leer_pasada([{"vv": "a1"}, {"vv": "a2"}], (0, 0, 1, 1))
    inundacion.leer_pasada([{"vv": "d1"}], (0, 0, 1, 1), rej)
    assert dict(vistas) == {"a1": None, "a2": rej, "d1": rej}   # el primero por ventana (define rej), el resto sobre ella


def test_el_corte_se_abre_en_la_overview_que_no_es_mas_gruesa_que_la_rejilla():
    from types import SimpleNamespace

    from affine import Affine

    ds = SimpleNamespace(res=(10.0, 10.0), overviews=lambda b: [2, 4, 8, 16])
    nivel = [inundacion._nivel_overview(ds, SimpleNamespace(transform=Affine(px, 0, 0, 0, -px, 0)))
             for px in (10.0, 15.0, 20.0, 35.0, 40.0, 500.0)]
    assert nivel == [None, None, 0, 0, 1, 3]   # 0 = overview 2×; 500 m: la más gruesa que hay (16×)


def test_se_mide_el_poligono_no_su_recuadro(radar):
    """San Jacinto del Cauca contaba la inundación del municipio vecino que caía en su recuadro."""
    mitad_este = {"type": "Polygon", "coordinates": [[[-75.17994, 8.635], [-75.177, 8.635], [-75.177, 8.641],
                                                      [-75.17994, 8.641], [-75.17994, 8.635]]]}
    r = inundacion.run_flood(mitad_este, Limits(), event_date="2021-08-27")
    # la inundación nueva (columnas 5–19) y el río (0–4) quedan en la mitad oeste: fuera del polígono
    assert r["ha"]["inundacion_nueva"] == 0.0 and r["ha"]["agua_permanente"] == 0.0
    assert r["ha"]["agua_que_se_retiro"] == pytest.approx(1.0, abs=0.05)   # la ciénaga (30–39) sí está dentro


def test_entrega_la_sensibilidad_al_umbral(radar):
    """La cifra puede triplicarse según el umbral: se entrega el rango con −15 y −18 dB."""
    r = inundacion.run_flood(AOI, Limits(), event_date="2021-08-27")
    s = r["sensibilidad_al_umbral"]
    assert {x["umbral_agua_db"] for x in s} <= {-15.0, -18.0} and s
    assert all(abs(x["umbral_agua_db"] - r["umbral_agua_db"]) >= 0.5 for x in s)
    assert all(x["inundacion_nueva_ha"] >= 0 and x["agua_permanente_ha"] >= 0 for x in s)
    assert "RANGO" in r["sensibilidad_significa"]


def test_un_umbral_mas_bajo_nunca_da_mas_agua():
    a = np.linspace(-30, -5, 100, dtype="float32").reshape(10, 10)
    d = a - 5
    pend = np.zeros_like(a)
    dentro = np.ones(a.shape, bool)
    s = inundacion._sensibilidad(a, d, -12.0, pend, None, dentro, 1.0)
    assert s[0]["agua_permanente_ha"] >= s[1]["agua_permanente_ha"]   # −15 ≥ −18
