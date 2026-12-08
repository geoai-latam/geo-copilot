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

AOI = {"type": "Polygon", "coordinates": [[[-75.2, 8.6], [-75.18, 8.6], [-75.18, 8.62], [-75.2, 8.62], [-75.2, 8.6]]]}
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
    rng = np.random.default_rng(7)   # speckle: sin ruido, Otsu empata y el umbral queda en el borde
    antes += rng.normal(0, 0.7, antes.shape).astype("float32")
    despues += rng.normal(0, 0.7, despues.shape).astype("float32")
    pend = np.zeros((40, 40), "float32")
    pend[25:28, 10:15] = 20.0
    monkeypatch.setattr(inundacion, "buscar", lambda bbox, d0, d1: [_escena("2021-08-20"), _escena("2021-09-01")])
    monkeypatch.setattr(inundacion, "leer_vv", lambda href, bbox, rejilla=None: engine.BandWindow(
        (antes if "08-20" in href else despues).copy(), _TR, "EPSG:32618", bbox))
    monkeypatch.setattr(inundacion, "pendiente_en", lambda rejilla, bbox: pend)


def test_hectareas_por_categoria(radar):
    r = inundacion.run_flood(AOI, Limits(), event_date="2021-08-27")
    assert r["ha"] == pytest.approx({"inundacion_nueva": 3.0, "agua_permanente": 2.0, "agua_que_se_retiro": 1.0},
                                    abs=0.05)
    assert r["criterio_umbral"].startswith("Otsu") and -26 <= r["umbral_agua_db"] <= -12
    assert r["px_ladera_descartados_pct"] > 0 and r["orbita"]["relativa"] == 150
    geo = tools_inundacion.resultado(r)
    assert [a["kind"] for a in geo["artifacts"]] == ["raster_tiles", "table"]


def test_umbral_pedido_y_fecha_invalida(radar):
    r = inundacion.run_flood(AOI, Limits(), event_date="2021-08-27", water_threshold_db=-25.0)
    assert r["ha"]["inundacion_nueva"] == 0.0 and r["criterio_umbral"] == "el pedido"
    with pytest.raises(engine.ImageryError, match="fecha"):
        inundacion.run_flood(AOI, Limits(), event_date="27/08/2021")
