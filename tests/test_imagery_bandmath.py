"""imagery-mcp: fórmula libre (EVI/SAVI/BSI y expresiones), índices NBR/MNDWI y el lienzo de
resultados (`/tiles-res/`). Offline: bandas sintéticas y GeoTIFF en un directorio temporal."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from imagery_mcp import bandmath, engine, lienzo, tools_bandmath
from imagery_mcp.config import Limits
from imagery_mcp.providers import Scene
from imagery_mcp.radiometria import INDICES
from rasterio.transform import from_origin

BANDAS = {"blue", "green", "red", "nir", "swir16", "swir22"}


def _evaluar(expr: str, **valores: float) -> float:
    arbol, _ = bandmath.analizar(expr, BANDAS)
    return float(bandmath.evaluar(arbol, {k: np.array([[v]], "float32") for k, v in valores.items()})[0, 0])


class TestRecetas:
    def test_evi_savi_bsi_dan_el_valor_de_la_literatura(self):
        r = {"blue": 0.04, "red": 0.05, "nir": 0.40, "swir16": 0.20}
        evi = 2.5 * (0.40 - 0.05) / (0.40 + 6 * 0.05 - 7.5 * 0.04 + 1)
        assert _evaluar(bandmath.RECETAS["evi"]["expr"], **r) == pytest.approx(evi, abs=1e-5)
        assert _evaluar(bandmath.RECETAS["savi"]["expr"], **r) == pytest.approx(1.5 * 0.35 / 0.95, abs=1e-5)
        bsi = ((0.20 + 0.05) - (0.40 + 0.04)) / ((0.20 + 0.05) + (0.40 + 0.04))
        assert _evaluar(bandmath.RECETAS["bsi"]["expr"], **r) == pytest.approx(bsi, abs=1e-5)

    def test_nbr_y_mndwi_son_indices_normalizados(self):
        assert INDICES["nbr"]["bandas"] == ("nir", "swir22")
        assert INDICES["mndwi"]["bandas"] == ("green", "swir16")

    def test_bandas_usadas_en_orden_y_sin_repetir(self):
        _, usadas = bandmath.analizar("(nir - red) / (nir + red) + nir * 0", BANDAS)
        assert usadas == ["nir", "red"]

    def test_where_comparacion_y_division_por_cero(self):
        assert _evaluar("where(nir > 0.3, 1, 0)", nir=0.4) == 1.0
        assert np.isnan(_evaluar("nir / (red - red)", nir=0.4, red=0.1))
        assert _evaluar("maximum(nir, red) ** 2", nir=0.5, red=0.1) == pytest.approx(0.25)


class TestFormulaSegura:
    @pytest.mark.parametrize("expr", [
        "__import__('os').system('x')", "nir.__class__", "open('x')", "nir[0]", "lambda: 1",
        "[nir]", "nir if red else blue", "nir ** red", "nir ** 10", "'texto'", "True + nir",
        "sqrt(x=nir)", "where(nir > 1)", "nir and red", "a + nir", "nir == red", "",
        "nir + " * 60 + "nir",
    ])
    def test_rechaza_lo_que_no_es_una_formula_de_bandas(self, expr):
        with pytest.raises(bandmath.FormulaInvalida):
            bandmath.analizar(expr, BANDAS)

    def test_funcion_suelta_como_valor_no_se_evalua(self):
        arbol, _ = bandmath.analizar("nir + where", BANDAS)
        with pytest.raises(bandmath.FormulaInvalida):
            bandmath.evaluar(arbol, {"nir": np.ones((1, 1), "float32")})

    def test_sin_bandas_no_es_un_indice(self):
        with pytest.raises(bandmath.FormulaInvalida, match="ninguna banda"):
            bandmath.analizar("1 + 2", BANDAS)


@pytest.fixture
def lienzo_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    return tmp_path


# Una ventana de 300×300 px de 10 m sobre Bogotá (UTM 18N)
_TRANSFORM = from_origin(600000, 510000, 10, 10)


class TestLienzo:
    def test_guarda_y_pinta_una_tesela(self, lienzo_tmp):
        datos = np.linspace(-1, 1, 300 * 300, dtype="float32").reshape(300, 300)
        datos[:10] = np.nan
        ident = lienzo.guardar(datos, _TRANSFORM, "EPSG:32618")
        assert (lienzo_tmp / f"{ident}.tif").is_file()
        from rasterio.warp import transform

        lon, lat = transform("EPSG:32618", "EPSG:4326", [601500], [508500])
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(lon[0], lat[0], 14)
        png = lienzo.LienzoTiles().render(ident, t.z, t.x, t.y, (-1.0, 1.0), "rdylgn")
        assert png.startswith(b"\x89PNG") and len(png) > 200

    def test_resultado_vencido_es_keyerror_y_fuera_es_transparente(self, lienzo_tmp):
        with pytest.raises(KeyError):
            lienzo.LienzoTiles().render("0" * 32, 14, 1, 1, (0.0, 1.0), "viridis")
        ident = lienzo.guardar(np.ones((50, 50), "float32"), _TRANSFORM, "EPSG:32618")
        from imagery_mcp.tiles_render import _TRANSPARENT_PNG

        assert lienzo.LienzoTiles().render(ident, 14, 0, 0, (0.0, 1.0), "viridis") == _TRANSPARENT_PNG

    def test_ruta_y_colormap(self):
        ident = "a" * 32
        assert lienzo.parse_ruta(f"/tiles-res/{ident}/14/4823/7900.png") == (ident, 14, 4823, 7900)
        assert lienzo.parse_ruta("/tiles-res/../etc/14/1/1.png") is None
        assert lienzo.parse_ruta(f"/tiles-res/{ident}/3/9/1.png") is None   # x fuera de la malla
        assert lienzo.colormap_de({"query_string": b"rescale=0,1&colormap=rdbu"}) == "rdbu"
        assert lienzo.colormap_de({"query_string": b"colormap=<script>"}) == "viridis"
        assert "colormap=rdylgn" in lienzo.url_teselas(ident, (-1, 1), "rdylgn")


class _Proveedor:
    name = "test"

    def __init__(self, escena):
        self.escena = escena

    def search(self, *a, **k):
        return [self.escena]

    def sign(self, href):
        return href


def _escena() -> Scene:
    bandas = {b: f"mem://{b}" for b in (*BANDAS, "visual")}
    return Scene(id="S2A_TEST", datetime="2026-11-20T15:00:00Z", cloud_pct=4.0,
                 bbox=[-75.0, 4.0, -73.0, 6.0], red_href="mem://red", nir_href="mem://nir",
                 provider="test", bands=bandas)


def test_run_band_math_de_punta_a_punta(lienzo_tmp, monkeypatch):
    refl = {"blue": 0.04, "green": 0.06, "red": 0.05, "nir": 0.40, "swir16": 0.20, "swir22": 0.10}

    def _leer(href, bbox, **kw):
        datos = np.full((40, 40), refl[href.split("//")[1]], "float32")
        datos[0, 0] = 0.0   # nodata del recorte en una sola banda: ese píxel queda sin valor
        return engine.BandWindow(datos, _TRANSFORM, "EPSG:32618", bbox)

    monkeypatch.setattr(engine, "read_band_window", _leer)
    aoi = {"type": "Polygon", "coordinates": [[[-74.11, 4.6], [-74.09, 4.6], [-74.09, 4.62], [-74.11, 4.62], [-74.11, 4.6]]]}
    r = tools_bandmath.run_band_math(_Proveedor(_escena()), aoi, Limits(), recipe="evi")
    evi = 2.5 * 0.35 / (0.40 + 0.30 - 0.30 + 1)
    assert r["stats"]["mean"] == pytest.approx(evi, abs=1e-3)
    assert r["stats"]["px_validos"] == 40 * 40 - 1
    assert r["index"]["bandas"] == ["nir", "red", "blue"] and r["index"]["nombre"] == "EVI"
    assert r["raster"]["url_template"].startswith("/tiles-res/") and r["raster"]["colormap"] == "rdylgn"
    assert r["cloud_mask"]["applied"] is False
    geo = tools_bandmath.resultado(r)
    assert [a["kind"] for a in geo["artifacts"]] == ["raster_tiles", "stats"]
    assert geo["facts"]["index"]["formula"] == bandmath.RECETAS["evi"]["expr"]


def test_formula_con_banda_que_la_coleccion_no_trae(lienzo_tmp):
    aoi = {"type": "Point", "coordinates": [-74.1, 4.6]}
    with pytest.raises(engine.ImageryError, match="rededge1"):
        tools_bandmath.run_band_math(_Proveedor(_escena()), aoi, Limits(), expression="rededge1 - red")
    with pytest.raises(engine.ImageryError, match="recipe"):
        tools_bandmath.run_band_math(_Proveedor(_escena()), aoi, Limits())


def test_evi_fuera_de_dominio_se_descarta_y_se_declara():
    datos = np.array([[0.5, 80.0, -70.0, np.nan]], "float32")
    assert bandmath.fuera_de_dominio(datos, bandmath.RECETAS["evi"]["dominio"]) == 2
    assert np.isnan(datos[0, 1:]).all() and datos[0, 0] == 0.5
    assert bandmath.fuera_de_dominio(np.ones((1, 1), "float32") * 99, None) == 0


def test_lienzo_categorico_no_mezcla_clases_al_alejarse(tmp_path, monkeypatch):
    import rasterio
    from rasterio.transform import from_origin

    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    clases = np.full((1024, 1024), np.nan, "float32")
    clases[::7, ::7] = 3.0                       # puntos sueltos de una clase sobre fondo sin dato
    ident = lienzo.guardar(clases, from_origin(500000, 900000, 10, 10), "EPSG:32618", categorica=True)
    with rasterio.open(lienzo.ruta_de(ident), overview_level=1) as src:
        ov = src.read(1, masked=True)
    assert set(np.unique(ov.compressed())) <= {3}   # nunca un valor intermedio ni un 0 inventado
    png = lienzo.LienzoTiles().render(ident, 9, 140, 240, (0, 255), "tab10")
    assert png[:4] == bytes([0x89]) + b"PNG"


def test_categorias_tab10_tienen_colores_distintos(tmp_path, monkeypatch):
    import io

    from PIL import Image
    from rasterio.transform import from_bounds

    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    clases = np.zeros((64, 64), "float32")
    clases[:, 16:32], clases[:, 32:48], clases[:, 48:] = 2, 3, np.nan
    ident = lienzo.guardar(clases, from_bounds(-74.2, 4.5, -74.0, 4.7, 64, 64), "EPSG:4326", categorica=True)
    import math

    z, n = 11, 2 ** 11
    x = int((-74.1 + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(4.6))) / math.pi) / 2 * n)
    img = Image.open(io.BytesIO(lienzo.LienzoTiles().render(ident, z, x, y, (0, 255), "tab10"))).convert("RGBA")
    colores = {c for _, c in img.getcolors(1 << 16) if c[3] == 255}
    assert len(colores) == 3   # azul, verde y rojo; antes las clases 0–4 salían del mismo azul
