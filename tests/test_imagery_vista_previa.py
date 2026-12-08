"""imagery-mcp: vista previa PNG para modelos con visión (`imagery_preview`). Offline."""

from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from imagery_mcp import engine, tools_vista_previa, vista_previa
from imagery_mcp.config import Limits
from imagery_mcp.providers import Scene
from rasterio.transform import from_origin

AOI = {"type": "Polygon", "coordinates": [[[-74.1, 4.6], [-74.09, 4.6], [-74.09, 4.61], [-74.1, 4.61], [-74.1, 4.6]]]}
ESCENA = Scene(id="S2B_MSIL2A_20260110T152649_R025_T18NWL_20260110T204206", datetime="2026-01-10T15:26:49Z",
               cloud_pct=3, bbox=[-75.0, 4.0, -73.0, 6.0], red_href="r", nir_href="n", provider="test",
               bands={b: f"mem://{b}" for b in ("red", "green", "blue", "nir")})


class _Proveedor:
    name = "test"

    def search(self, *a, **kw):
        return [ESCENA]

    def sign(self, h):
        return h


@pytest.fixture
def bandas(monkeypatch):
    def _leer(href, bbox, max_lado_px=None, **kw):
        lado = min(300, max_lado_px or 300)
        rng = np.random.default_rng(0)
        datos = (rng.random((lado, lado)) * 0.2 + 0.02).astype("float32")
        datos[:10] = 0.0   # franja sin dato
        return engine.BandWindow(datos, from_origin(600000, 510000, 10 * 300 / lado, 10 * 300 / lado),
                                 "EPSG:32618", bbox)

    monkeypatch.setattr(engine, "read_band_window", _leer)


def _imagen(r: dict):
    from PIL import Image

    return Image.open(io.BytesIO(base64.b64decode(r["png_b64"])))


@pytest.mark.parametrize("producto", ["true_color", "false_color", "ndvi", "evi"])
def test_png_de_cada_producto(bandas, producto):
    r = vista_previa.run_preview(_Proveedor(), AOI, Limits(), product=producto, max_px=128)
    img = _imagen(r)
    assert img.format == "PNG" and max(img.size) <= 128 and img.mode == "RGB"
    assert r["pct_px_sin_dato"] > 0 and "nube" in r["gris_es"]
    assert np.asarray(img)[0, 0].tolist() == [96, 96, 96]   # lo enmascarado es gris, no suelo


def test_resultado_mcp_trae_imagen_y_hechos(bandas):
    res = tools_vista_previa.resultado(vista_previa.run_preview(_Proveedor(), AOI, Limits(), max_px=64))
    tipos = [c.type for c in res.content]
    assert tipos == ["image", "text"] and res.content[0].mimeType == "image/png"
    assert res.structuredContent["geo_result"] == "1" and "png_b64" not in res.structuredContent["facts"]
    assert res.structuredContent["facts"]["escena"]["id"] == ESCENA.id


def test_error_queda_como_dato():
    res = tools_vista_previa.resultado({"error": "sin escenas"})
    assert res.content[0].type == "text" and res.structuredContent == {"error": "sin escenas"}


def test_tope_de_lado(bandas):
    r = vista_previa.run_preview(_Proveedor(), AOI, Limits(), max_px=5000)
    assert max(_imagen(r).size) <= vista_previa.MAX_LADO


def test_escoge_la_escena_con_mas_area_valida_no_la_menos_nublada(monkeypatch):
    """Chocó: la escena «menos nublada» tapaba el AOI entero. Gana la que deja más área válida DENTRO."""
    tapada = Scene(id="S2A_TAPADA", datetime="2024-05-30T15:36:00Z", cloud_pct=2, bbox=[-75.0, 4.0, -73.0, 6.0],
                   red_href="r", nir_href="n", provider="test", bands={b: f"mem://tapada/{b}" for b in ("red", "green", "blue")})
    limpia = Scene(id="S2B_LIMPIA", datetime="2024-08-10T15:36:00Z", cloud_pct=15, bbox=[-75.0, 4.0, -73.0, 6.0],
                   red_href="r", nir_href="n", provider="test", bands={b: f"mem://limpia/{b}" for b in ("red", "green", "blue")})

    class Prov(_Proveedor):
        def search(self, *a, **kw):
            return [tapada, limpia]

    def _leer(href, bbox, max_lado_px=None, **kw):
        lado = min(100, max_lado_px or 100)
        datos = np.full((lado, lado), 0.1, "float32")
        if "tapada" in href:
            datos[: int(lado * 0.9)] = 0.0   # 90 % sin dato en el AOI
        return engine.BandWindow(datos, from_origin(600000, 510000, 10, 10), "EPSG:32618", bbox)

    monkeypatch.setattr(engine, "read_band_window", _leer)
    r = vista_previa.run_preview(Prov(), AOI, Limits(), max_px=64)
    assert r["escena"]["id"] == "S2B_LIMPIA"
    assert {e["id"]: e["valido_en_aoi_pct"] for e in r["escenas_probadas"]}["S2A_TAPADA"] < 20


def test_un_punto_se_mira_en_su_cuadro():
    caja = vista_previa.cuadro_si_es_punto({"type": "Point", "coordinates": [-76.528, 1.030]}, 500)
    (x0, y0), (x1, _), (_, y1) = caja["coordinates"][0][0], caja["coordinates"][0][1], caja["coordinates"][0][2]
    assert abs((x1 - x0) * 111_320 - 1000) < 5 and abs((y1 - y0) * 110_574 - 1000) < 5
    fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
                                                     "geometry": {"type": "Point", "coordinates": [-76.5, 1.0]}}]}
    assert vista_previa.cuadro_si_es_punto(fc, 500)["type"] == "Polygon"
    assert vista_previa.cuadro_si_es_punto(AOI, 500) is AOI            # un polígono queda igual


def test_preview_desde_un_punto(bandas):
    r = vista_previa.run_preview(_Proveedor(), {"type": "Point", "coordinates": [-74.095, 4.605]}, Limits(), max_px=64)
    assert r["png_b64"] and r["bounds"]
