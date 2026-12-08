"""imagery_urban_growth: serie por época, cambio y proyecciones marcadas (sin red)."""

import numpy as np
import pytest
from imagery_mcp import lienzo, urbano
from imagery_mcp.config import Limits
from rasterio.transform import from_origin


def caja(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


@pytest.fixture
def falso(monkeypatch, tmp_path):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    paso = 0.000833333
    tr = from_origin(-74.0, 4.01, paso, paso)

    def leer(bbox):
        n = 12
        capas = {}
        for e in urbano.EPOCAS:
            a = np.zeros((n, n), "uint16")
            a[:, : 2 + (e - 1975) // 10] = 5000   # columnas construidas que crecen con el tiempo
            capas[e] = a
        return capas, tr

    monkeypatch.setattr(urbano, "leer", leer)
    return tr


def test_serie_cambio_y_proyeccion(falso):
    r = urbano.run_urban_growth(caja(-74.0, 4.0, -73.99, 4.01), Limits(), year_a=2000, year_b=2020)
    por_anio = {s["anio"]: s for s in r["serie"]}
    assert por_anio[2000]["construido_ha"] == pytest.approx(12 * 4 * 0.5)        # 4 columnas × 12 filas × 5000 m²
    assert por_anio[2020]["construido_ha"] == pytest.approx(12 * 6 * 0.5)
    assert r["cambio"]["ha"] == pytest.approx(12.0) and r["cambio"]["pct"] == pytest.approx(50.0)
    assert r["cambio"]["tasa_anual_pct"] == pytest.approx(100 * (1.5 ** (1 / 20) - 1), abs=0.01)
    assert por_anio[2025]["tipo"] == "proyectado" and por_anio[2020]["tipo"] == "observado"
    assert r["cambio"]["incluye_proyeccion"] is False and "doi" in r["cita"]


def test_cambio_hacia_proyeccion_lo_marca(falso):
    r = urbano.run_urban_growth(caja(-74.0, 4.0, -73.99, 4.01), Limits(), year_a=2020, year_b=2030)
    assert r["cambio"]["incluye_proyeccion"] is True


@pytest.mark.parametrize("a,b", [(2001, 2020), (2020, 2000), (2020, 2020)])
def test_anios_invalidos(falso, a, b):
    from imagery_mcp.engine import ImageryError

    with pytest.raises(ImageryError):
        urbano.run_urban_growth(caja(-74.0, 4.0, -73.99, 4.01), Limits(), year_a=a, year_b=b)


def test_un_punto_no_es_un_area(falso):
    from imagery_mcp.engine import ImageryError

    with pytest.raises(ImageryError, match="necesita un ÁREA"):
        urbano.run_urban_growth({"type": "Point", "coordinates": [-72.9, 11.0]}, Limits())
