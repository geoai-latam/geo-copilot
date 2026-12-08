"""imagery-mcp: compuesto sin nubes (`imagery_cloudfree_composite`) y lienzo RGB. Offline."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from imagery_mcp import compuesto, engine, lienzo, tools_compuesto
from imagery_mcp.config import Limits
from imagery_mcp.providers import Scene
from rasterio.transform import from_origin

AOI = {"type": "Polygon", "coordinates": [[[-74.1, 4.6], [-74.09, 4.6], [-74.09, 4.61], [-74.1, 4.61], [-74.1, 4.6]]]}
_TR = from_origin(600000, 510000, 10, 10)
BANDAS = ("red", "green", "blue", "nir")


def _s2(fecha: str, nubes: float) -> Scene:
    f = fecha.replace("-", "")
    return Scene(id=f"S2B_MSIL2A_{f}T152649_R025_T18NWL_{f}T204206", datetime=f"{fecha}T15:26:49Z",
                 cloud_pct=nubes, bbox=[-75.0, 4.0, -73.0, 6.0], red_href="mem://red", nir_href="mem://nir",
                 provider="test", bands={b: f"mem://{b}/{fecha}" for b in BANDAS})


class _Proveedor:
    name = "test"

    def __init__(self, escenas):
        self.escenas = escenas

    def search(self, aoi, d0, d1, nubes, limit, **kw):
        return [s for s in self.escenas if d0 <= s.datetime[:10] <= d1 and s.cloud_pct < nubes][:limit]

    def sign(self, h):
        return h


#: Cada fecha "ve" un cuadrante distinto con nube (0 = nodata); la mediana debe rellenarlo todo.
_NUBE = {"2026-01-05": (slice(0, 10), slice(0, 10)), "2026-02-05": (slice(10, 20), slice(10, 20)),
         "2026-03-05": (slice(0, 10), slice(10, 20))}


@pytest.fixture
def bandas(monkeypatch, tmp_path):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))

    def _leer(href, bbox, **kw):
        banda, fecha = href.split("//")[1].split("/")
        valor = {"red": 0.05, "green": 0.08, "blue": 0.04, "nir": 0.35}[banda]
        datos = np.full((20, 20), valor, "float32")
        if fecha == "2026-03-05":
            datos[:] = valor * 3   # una fecha atípica (bruma): la mediana no se la cree
        if fecha in _NUBE:
            datos[_NUBE[fecha]] = 0.0
        return engine.BandWindow(datos, _TR, "EPSG:32618", bbox)

    monkeypatch.setattr(engine, "read_band_window", _leer)


ESCENAS = [_s2("2026-01-05", 40), _s2("2026-02-05", 30), _s2("2026-03-05", 20), _s2("2026-03-20", 50)]


def test_ndvi_rellena_lo_que_ninguna_escena_sola_ve(bandas):
    r = compuesto.run_cloudfree_composite(_Proveedor(ESCENAS), AOI, Limits(), product="ndvi",
                                          date_from="2026-01-01", date_to="2026-03-31")
    cob = r["cobertura"]
    assert cob["aoi_con_dato_pct"] == 100.0 and cob["mejor_escena_sola_pct"] == 100.0   # 03-20 está despejada
    assert len(r["escenas"]) == 4 and r["escenas"][0]["nubes_pct"] == 20   # ordenadas por nube
    ndvi = (0.35 - 0.05) / (0.35 + 0.05)
    assert r["stats"]["p50"] == pytest.approx(ndvi, abs=1e-3)
    assert r["raster"]["url_template"].startswith("/tiles-res/") and "colormap=" in r["raster"]["url_template"]


def test_sin_escena_despejada_el_compuesto_gana(bandas):
    nubladas = ESCENAS[:3]
    r = compuesto.run_cloudfree_composite(_Proveedor(nubladas), AOI, Limits(), product="ndvi",
                                          date_from="2026-01-01", date_to="2026-03-31")
    assert r["cobertura"]["mejor_escena_sola_pct"] == 75.0 and r["cobertura"]["aoi_con_dato_pct"] == 100.0
    assert r["cobertura"]["observaciones_por_pixel"]["min"] == 2


def test_color_real_y_teselas_rgb(bandas):
    r = compuesto.run_cloudfree_composite(_Proveedor(ESCENAS), AOI, Limits(), date_from="2026-01-01",
                                          date_to="2026-03-31")
    assert r["raster"]["colormap"] == "rgb" and r["stats"] is None
    assert r["cobertura"]["observaciones_por_pixel"]["min"] == 3   # cada cuadrante nublado en 1 de 4
    ident = r["raster"]["url_template"].split("/")[2]
    import rasterio

    with rasterio.open(lienzo.ruta_de(ident)) as src:
        assert src.count == 3
        assert np.nanmedian(src.read(1)) == pytest.approx(0.05, abs=1e-4)   # rojo: la bruma no entra
    geo = tools_compuesto.resultado(r)
    assert [a["kind"] for a in geo["artifacts"]] == ["raster_tiles", "stats"]
    assert "raster" not in geo["facts"]


def test_lienzo_pinta_rgb(tmp_path, monkeypatch):
    from rasterio.transform import from_bounds

    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    rgb = np.stack([np.full((64, 64), v, "float32") for v in (0.3, 0.15, 0.0)])
    rgb[:, :8] = np.nan
    ident = lienzo.guardar(rgb, from_bounds(-74.2, 4.5, -74.0, 4.7, 64, 64), "EPSG:4326")
    png = lienzo.LienzoTiles().render(ident, 10, 301, 498, (0.0, 0.3), "rgb")
    assert png[:4] == b"\x89PNG"


def test_errores_honestos(bandas):
    with pytest.raises(engine.ImageryError, match="al menos 2"):
        compuesto.run_cloudfree_composite(_Proveedor(ESCENAS[:1]), AOI, Limits(), date_from="2026-01-01",
                                          date_to="2026-01-31")
    with pytest.raises(engine.ImageryError, match="1 año"):
        compuesto.run_cloudfree_composite(_Proveedor(ESCENAS), AOI, Limits(), date_from="2024-01-01",
                                          date_to="2026-01-31")
    with pytest.raises(engine.ImageryError, match="índice"):
        compuesto.run_cloudfree_composite(_Proveedor(ESCENAS), AOI, Limits(), product="xyz")
