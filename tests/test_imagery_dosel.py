"""imagery_canopy_height: quadkeys, área Mercator y estadísticas por clase (sin red)."""

import numpy as np
import pytest
from imagery_mcp import dosel, lienzo
from imagery_mcp.config import Limits


def caja(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def test_quadkey_de_guaviare_es_la_tesela_real():
    assert dosel.quadkeys((-72.75, 2.05, -72.70, 2.10)) == ["0322332021"]   # existe en el bucket de Meta
    assert len(dosel.quadkeys((-72.9, 2.0, -72.5, 2.4))) == 4                 # cruza un borde en x y en y


def test_ha_por_fila_corrige_mercator():
    from rasterio.transform import from_origin

    ecuador = dosel.ha_por_fila(from_origin(0, 100.0, 100.0, 100.0), 1)[0, 0]
    assert ecuador == pytest.approx(1.0, rel=1e-3)                             # 100 m × 100 m = 1 ha
    y60 = 6378137.0 * np.arcsinh(np.tan(np.radians(60.0)))
    assert dosel.ha_por_fila(from_origin(0, y60 + 50, 100.0, 100.0), 1)[0, 0] == pytest.approx(0.25, rel=0.01)


@pytest.fixture
def falso(monkeypatch, tmp_path):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))

    def leer(bbox):
        tr, alto, ancho = dosel.rejilla(bbox)
        h = np.zeros((alto, ancho), "uint8")
        h[:, : ancho // 2] = 25          # mitad bosque alto
        h[: alto // 4, ancho // 2:] = 3  # un cuarto de la otra mitad arbustos
        h[alto // 2, :] = dosel.NODATA      # una fila sin dato, dentro del AOI (el borde ya no cuenta entero)
        return {"altura": h, "transform": tr, "alto": alto, "ancho": ancho, "quadkeys": ["x"], "teselas_leidas": 1}

    monkeypatch.setattr(dosel, "leer", leer)


def test_clases_y_umbral(falso):
    r = dosel.run_canopy_height(caja(-74.0, 4.0, -73.99, 4.01), Limits())
    assert r["pct_sobre_umbral"] == pytest.approx(50, abs=1)
    clases = {c["clase_m"]: c["ha"] for c in r["ha_por_clase_de_altura"]}
    assert clases["20–30"] == pytest.approx(r["ha_sobre_umbral"])
    assert clases["2–5"] == pytest.approx(r["aoi_valido_ha"] / 8, rel=0.05)
    assert r["aoi_valido_ha"] == pytest.approx(sum(clases.values()), rel=1e-6)
    assert r["altura_m"]["p90"] == 25 and r["licencia"] == "CC BY 4.0"
    assert 0 < r["pct_sin_dato"] < 5   # la fila sin dato
    assert r["fecha_imagenes"]["metadatos"][0].endswith("/metadata/x.geojson")


def test_umbral_propio(falso):
    r = dosel.run_canopy_height(caja(-74.0, 4.0, -73.99, 4.01), Limits(), min_height_m=2)
    assert r["pct_sobre_umbral"] == pytest.approx(62.5, abs=1.5)


def test_sin_teselas_lo_dice(monkeypatch):
    from imagery_mcp.engine import ImageryError

    monkeypatch.setattr(dosel, "leer", lambda bbox: {"teselas_leidas": 0})
    with pytest.raises(ImageryError, match="no tiene teselas"):
        dosel.run_canopy_height(caja(-30.0, 0.0, -29.99, 0.01), Limits())


def test_nivel_de_overview_segun_el_paso():
    assert dosel.nivel_overview(dosel.PASO_NATIVO) is None          # predio: nativo
    assert dosel.nivel_overview(dosel.PASO_NATIVO * 2.5) == 0       # ×2
    assert dosel.nivel_overview(30.0) == 3                          # ×16 = 19 m ≤ 30 m < ×32
    assert dosel.nivel_overview(500.0) == 5                         # el más grueso


def test_una_featurecollection_mide_el_poligono_no_el_recuadro():
    """El límite de lugares-mcp llega como FeatureCollection: antes dosel medía el recuadro entero."""
    from imagery_mcp import embeddings as emb_mod
    from imagery_mcp.embeddings_ops import _mascara as mascara_emb
    from rasterio.transform import from_origin

    tri = {"type": "Polygon", "coordinates": [[[-74.1, 4.6], [-74.0, 4.6], [-74.1, 4.7], [-74.1, 4.6]]]}
    fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": tri}]}
    tr, alto, ancho = dosel.rejilla((-74.1, 4.6, -74.0, 4.7))
    m_geo, m_fc = dosel._mascara(tri, tr, (alto, ancho)), dosel._mascara(fc, tr, (alto, ancho))
    assert (m_geo == m_fc).all() and 0.4 < m_fc.mean() < 0.6
    from rasterio.warp import transform

    x, y = transform("EPSG:4326", "EPSG:32618", [-74.1], [4.7])
    emb = emb_mod.Embeddings(np.zeros((emb_mod.DIMS, 1110, 1110), "int8"), from_origin(x[0], y[0], 10, 10),
                             "EPSG:32618", 2024, [])
    assert (mascara_emb(tri, emb) == mascara_emb(fc, emb)).all() and mascara_emb(fc, emb).any()
