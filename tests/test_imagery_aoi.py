"""La máscara que mide áreas: por centro de píxel (sin sesgo), y solo si no cubre ninguno, lo que toca."""

import numpy as np
import pytest
from imagery_mcp.aoi import mascara_area
from rasterio.transform import from_origin

TR = from_origin(0, 100, 10, 10)          # 10 × 10 px de 10 m


def _caja(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def test_el_borde_no_infla_el_area():
    """Una caja de 25 × 25 m no alineada: all_touched contaba 4 × 4 = 16 px (160 % del área real); por
    centro de píxel quedan los que de verdad cubre, cerca del 100 %."""
    m = mascara_area([_caja(12, 52, 37, 77)], (10, 10), TR)
    area_real_px = 25 * 25 / 100
    assert m.sum() == pytest.approx(area_real_px, abs=3) and m.sum() < 16


def test_poligono_menor_que_un_pixel_no_queda_vacio():
    m = mascara_area([_caja(12, 52, 14, 54)], (10, 10), TR)
    assert m.sum() == 1 and m[4, 1]


def test_en_promedio_no_hay_sesgo():
    """Muchas cajas desplazadas: el área medida promedia el área real (all_touched la inflaba siempre)."""
    rng = np.random.default_rng(0)
    medido, real = 0.0, 0.0
    for _ in range(2000):
        x, y, lado = 10 + rng.uniform(0, 10), 10 + rng.uniform(0, 10), rng.uniform(30, 60)  # desfase parejo en el píxel
        medido += mascara_area([_caja(x, y, x + lado, y + lado)], (10, 10), TR).sum() * 100
        real += lado ** 2
    assert medido / real == pytest.approx(1.0, abs=0.02)
