"""imagery-mcp: embeddings AlphaEarth (lector sur-arriba, parecido, cambio, clasificación). Offline:
GeoTIFF sintéticos de 64 bandas int8 SUR-ARRIBA como los de source.coop."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from affine import Affine
from imagery_mcp import embeddings, embeddings_ops, engine, lienzo, tools_embeddings
from imagery_mcp.config import Limits

X0, Y0, N = 600000.0, 530000.0, 200   # esquina SUROESTE (UTM 18N), 200×200 px de 10 m
CRS = "EPSG:32618"


def _bbox_utm_a_4326(x0, y0, x1, y1):
    from rasterio.warp import transform_bounds

    return transform_bounds(CRS, "EPSG:4326", x0, y0, x1, y1)


def _vector(i: int) -> np.ndarray:
    """Vector unitario cuantizado de la «clase» i (ejes distintos → coseno ~0 entre clases)."""
    v = np.zeros(64)
    v[i * 8:(i + 1) * 8] = 1 / np.sqrt(8)
    return (np.sign(v) * np.sqrt(np.abs(v)) * 127.5).round().astype("int8")


def _tif(ruta: Path, clases: np.ndarray) -> str:
    """Escribe en orden SUR-ARRIBA: la fila 0 del archivo es la del SUR (como AlphaEarth)."""
    import rasterio

    datos = np.stack([_vector(c) for c in clases.ravel()], axis=1).reshape(64, *clases.shape)
    datos[:, clases == 9] = -128
    with rasterio.open(ruta, "w", driver="GTiff", width=N, height=N, count=64, dtype="int8", nodata=-128,
                       crs=CRS, transform=Affine(10, 0, X0, 0, 10, Y0)) as dst:
        dst.write(datos[:, ::-1])   # norte-arriba en memoria → sur-arriba en disco
    return str(ruta)


@pytest.fixture
def datos(tmp_path, monkeypatch):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path / "lienzo"))
    a = np.zeros((N, N), int)        # norte-arriba: fila 0 = norte
    a[:50, :50] = 1                  # NOROESTE: clase 1 («mina»)
    a[150:, 150:] = 2                # SURESTE: clase 2
    b = a.copy()
    b[:50, 100:150] = 1              # en el año b aparece otra «mina» al norte
    b[195:, :5] = 9                  # sin dato
    rutas = {2020: _tif(tmp_path / "a.tif", a), 2024: _tif(tmp_path / "b.tif", b)}
    monkeypatch.setattr(embeddings, "teselas_de",
                        lambda bbox, anio: [{"url": rutas[anio], "crs": CRS, "zona": "18N"}] if anio in rutas else [])
    return a, b


AOI_UTM = (X0, Y0, X0 + N * 10, Y0 + N * 10)


def _caja(x0, y0, x1, y1):
    lo0, la0, lo1, la1 = _bbox_utm_a_4326(x0, y0, x1, y1)
    return {"type": "Polygon", "coordinates": [[[lo0, la0], [lo1, la0], [lo1, la1], [lo0, la1], [lo0, la0]]]}


AOI = _caja(*AOI_UTM)
NOROESTE = _caja(X0 + 100, Y0 + N * 10 - 400, X0 + 400, Y0 + N * 10 - 100)


def test_lector_norte_arriba_y_descuantizado(datos):
    a, _ = datos
    emb = embeddings.leer(tuple(_bbox_utm_a_4326(*AOI_UTM)), 2020)
    norma = np.linalg.norm(emb.vectores(), axis=0)
    assert np.allclose(norma[emb.valido], 1.0, atol=0.02)
    r, c = map(int, ~emb.transform * (X0 + 250, Y0 + N * 10 - 250))   # cerca de la esquina noroeste
    assert np.array_equal(emb.crudo[:, r, c], _vector(1))   # la «mina» quedó ARRIBA a la izquierda


def test_similar_encuentra_la_clase_del_ejemplo(datos):
    r = embeddings_ops.run_similar(AOI, NOROESTE, Limits(), year=2020)
    ha_09 = next(u for u in r["ha_por_umbral"] if u["umbral"] == 0.9)["ha"]
    assert ha_09 == pytest.approx(50 * 50 * 0.01, rel=0.15)   # 2.500 px de 10 m ≈ 25 ha
    assert r["ejemplo"]["similitud_interna_mediana"] > 0.99 and "Google" in r["cita"]
    geo = tools_embeddings.resultado(r, "s", "t", ["umbral", "ha", "pct"])
    assert [x["kind"] for x in geo["artifacts"]] == ["raster_tiles", "table"] and "raster" not in geo["facts"]


def test_cambio_entre_anios(datos):
    r = embeddings_ops.run_change(AOI, Limits(), year_a=2020, year_b=2024)
    ha_05 = next(u for u in r["ha_por_umbral"] if u["umbral"] == 0.5)["ha"]
    assert ha_05 == pytest.approx(50 * 50 * 0.01, rel=0.15)   # solo la mina nueva
    with pytest.raises(engine.ImageryError, match="distintos"):
        embeddings_ops.run_change(AOI, Limits(), year_a=2020, year_b=2020)


def test_clasificar_con_pocos_puntos(datos):
    def punto(x, y, clase):
        lon, lat, *_ = _bbox_utm_a_4326(x, y, x, y)
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {"clase": clase}}

    top = Y0 + N * 10
    muestras = {"type": "FeatureCollection", "features": [
        *(punto(X0 + 50 + 60 * i, top - 50 - 60 * i, "mina") for i in range(4)),
        *(punto(X0 + 1550 + 60 * i, Y0 + 50 + 60 * i, "agua") for i in range(4)),
        *(punto(X0 + 1000 + 60 * i, Y0 + 1000 + 30 * i, "pasto") for i in range(4)),
    ]}
    r = embeddings_ops.run_classify(AOI, muestras, Limits(), year=2020, k=3)
    por = {c["clase"]: c for c in r["clases"]}
    assert r["exactitud_validacion_cruzada"] == 1.0
    assert por["mina"]["ha"] == pytest.approx(25, rel=0.15) and por["agua"]["ha"] == pytest.approx(25, rel=0.15)


def test_errores_honestos(datos):
    with pytest.raises(engine.ImageryError, match="2017"):
        embeddings_ops.run_similar(AOI, NOROESTE, Limits(), year=2016)
    lejos = _caja(X0 - 9000, Y0 - 9000, X0 - 8000, Y0 - 8000)
    with pytest.raises(engine.ImageryError, match="ejemplo"):
        embeddings_ops.run_similar(AOI, lejos, Limits(), year=2020)
    with pytest.raises(engine.ImageryError, match="puntos"):
        embeddings_ops.run_classify(AOI, {"type": "FeatureCollection", "features": []}, Limits(), year=2020)
