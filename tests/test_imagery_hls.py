"""HLS v2 (Harmonized Landsat Sentinel-2): colecciones, factor de la especificación, Fmask, nodata −9999
y la serie «hls» que junta los dos sensores."""

from datetime import date

import numpy as np
import pytest
import rasterio
from imagery_mcp import engine, pares, series
from imagery_mcp.estadisticas import mascara_de_nubes
from imagery_mcp.providers import COLECCIONES, parse_item
from rasterio.transform import from_origin


def _item(coleccion: str, nir: str) -> dict:
    bandas = {k: {"href": f"https://hls/{k}.tif"} for k in ("B02", "B03", "B04", nir, "Fmask")}
    return {"id": f"HLS.{'S' if 's30' in coleccion else 'L'}30.T18NWL.2024058T152651.v2.0",
            "properties": {"datetime": "2024-02-27T15:26:51Z", "eo:cloud_cover": 12.0},
            "bbox": [-74.2, 4.5, -73.2, 5.4], "assets": bandas}


@pytest.mark.parametrize("coleccion, nir", [("hls2-s30", "B8A"), ("hls2-l30", "B05")])
def test_hls_lee_su_nir_y_el_factor_de_la_especificacion(coleccion, nir):
    s = parse_item(_item(coleccion, nir), COLECCIONES[coleccion], "planetary-computer")
    assert s.nir_href.endswith(f"/{nir}.tif") and s.scl_href.endswith("/Fmask.tif") and s.mask_kind == "fmask"
    f = s.scaling["red"]
    assert (f.scale, f.offset, f.source) == (1e-4, 0.0, "especificacion-coleccion")


def test_fmask_quita_nube_adyacente_y_sombra_no_agua_ni_nieve():
    fmask = np.array([0, 1 << 1, 1 << 2, 1 << 3, 1 << 4, 1 << 5, 1 << 0, 255], dtype="uint8")
    assert mascara_de_nubes(fmask, "fmask").tolist() == [False, True, True, True, False, False, False, True]


def test_el_nodata_menos_9999_no_es_reflectancia(tmp_path):
    """Sin esto, −9999 × 1e-4 = −0,9999 entraba al índice como un píxel válido."""
    ruta = tmp_path / "b04.tif"
    datos = np.full((20, 20), 800, "int16")
    datos[:5] = -9999
    with rasterio.open(ruta, "w", driver="GTiff", width=20, height=20, count=1, dtype="int16", nodata=-9999,
                       crs="EPSG:4326", transform=from_origin(-74.0, 4.62, 0.001, 0.001)) as ds:
        ds.write(datos, 1)
    w = engine.read_band_window(str(ruta), (-74.0, 4.6, -73.98, 4.62),
                                scaling=COLECCIONES["hls2-s30"].escala_fija)
    assert np.isnan(w.data[:5]).all() and np.allclose(w.data[5:], 0.08)


def test_la_geometria_de_vista_de_hls_es_su_tesela():
    assert pares.geometria("HLS.S30.T18NWL.2024058T152651.v2.0") == "18NWL"
    assert pares.geometria("HLS.L30.T18NWL.2024053T151249.v2.0") == "18NWL"


def test_la_serie_hls_junta_los_dos_sensores():
    pedidas = []

    class Prov:
        def search(self, aoi, d0, d1, nubes, limite, collection=None):
            pedidas.append(collection)
            return [collection]

    escenas = series.buscar_escenas(Prov(), (-74.1, 4.6, -74.0, 4.7), date(2024, 1, 1), date(2024, 6, 1), 60.0, "hls")
    assert pedidas == ["hls2-s30", "hls2-l30"] and escenas == ["hls2-s30", "hls2-l30"]
    pedidas.clear()
    series.buscar_escenas(Prov(), (-74.1, 4.6, -74.0, 4.7), date(2024, 1, 1), date(2024, 6, 1), 60.0, None)
    assert pedidas == [None]
