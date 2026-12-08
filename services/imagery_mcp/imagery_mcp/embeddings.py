"""EMBEDDINGS ANUALES de AlphaEarth Foundations (Google DeepMind): cada píxel de 10 m es un vector de
64 dimensiones (norma 1) que resume UN AÑO de observaciones ópticas, radar y térmicas. Dos píxeles
con vectores parecidos son «el mismo tipo de lugar»; el mismo píxel con vectores distintos en dos
años «cambió». Con eso salen búsquedas por ejemplo, detección de cambio y clasificación con pocos
puntos, sin entrenar un modelo.

Datos: el espejo en COG de source.coop (Taylor Geospatial Engine), sin firma:
``s3://us-west-2.opendata.source.coop/tge-labs/aef/v1/annual/{año}/{zona}/….tiff`` con el índice
``aef_index.parquet``. Años 2017–2025. int8 por banda; nodata −128; se descuantiza con
``(v/127,5)² · signo(v)``. OJO: los GeoTIFF están SUR-ARRIBA (tamaño de píxel y positivo), así que la
ventana se calcula a mano y las filas se invierten.

Licencia CC BY 4.0: «The AlphaEarth Foundations Satellite Embedding dataset is produced by Google
and Google DeepMind». Va en cada resultado.
"""

from __future__ import annotations

import math
import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import numpy as np

BASE_HTTP = "https://data.source.coop/tge-labs/aef/v1/annual"
INDICE = f"{BASE_HTTP}/aef_index.parquet"
ANIOS = range(2017, 2026)
DIMS = 64
LADO_MAX = 1200
HILOS = 8
FUENTE = {
    "fuente": "AlphaEarth Foundations Satellite Embedding (anual, 10 m), espejo COG de source.coop/tge-labs/aef",
    "licencia": "CC BY 4.0",
    "cita": "The AlphaEarth Foundations Satellite Embedding dataset is produced by Google and Google DeepMind.",
}
_cache_indice: OrderedDict[tuple, list] = OrderedDict()
_candado = threading.Lock()


def _eng():
    from imagery_mcp import engine

    return engine


@dataclass
class Embeddings:
    """(64, alto, ancho) int8 crudo (−128 = sin dato), en su UTM, norte arriba."""

    crudo: np.ndarray
    transform: Any
    crs: Any
    anio: int
    teselas: list[str]

    @property
    def valido(self) -> np.ndarray:
        return (self.crudo != -128).all(axis=0)

    def vectores(self, filas: slice = slice(None)) -> np.ndarray:
        """Descuantizados (float32) de un tramo de filas: se trabaja por tramos para no duplicar memoria."""
        v = self.crudo[:, filas].astype("float32") / 127.5
        return np.sign(v) * v * v


def teselas_de(bbox: tuple, anio: int) -> list[dict]:
    """Los COG del año que tocan el bbox (DuckDB sobre el índice remoto; caché en memoria)."""
    clave = (tuple(round(c, 4) for c in bbox), anio)
    with _candado:
        if clave in _cache_indice:
            return _cache_indice[clave]
    import duckdb

    con = duckdb.connect()
    try:
        ext = os.environ.get("DUCKDB_EXTENSION_DIR")
        if ext:   # en la imagen la extensión viene instalada (el rootfs es de solo lectura y sin home)
            con.execute(f"SET extension_directory = '{ext}'")
        con.execute("SET enable_progress_bar = false; INSTALL httpfs; LOAD httpfs;")
        filas = con.execute(
            f"SELECT path, crs, utm_zone FROM read_parquet('{INDICE}') WHERE year = ? AND wgs84_west <= ? AND "
            "wgs84_east >= ? AND wgs84_south <= ? AND wgs84_north >= ?",
            [anio, bbox[2], bbox[0], bbox[3], bbox[1]]).fetchall()
    finally:
        con.close()
    res = [{"url": p.replace("s3://us-west-2.opendata.source.coop/tge-labs/aef/v1/annual", BASE_HTTP),
            "crs": c, "zona": z} for p, c, z in filas]
    with _candado:
        _cache_indice[clave] = res
        while len(_cache_indice) > 256:
            _cache_indice.popitem(last=False)
    return res


def _rejilla(bbox: tuple, crs: str, lado_max: int) -> tuple[Any, int, int]:
    """Rejilla norte-arriba del AOI en el UTM de las teselas, a 10 m o más grueso si pasa de lado_max."""
    from affine import Affine
    from rasterio.warp import transform_bounds

    x0, y0, x1, y1 = transform_bounds("EPSG:4326", crs, *bbox)
    paso = 10.0 * max(1, math.ceil(max(x1 - x0, y1 - y0) / 10.0 / lado_max))
    x0, y1 = math.floor(x0 / paso) * paso, math.ceil(y1 / paso) * paso
    ancho, alto = max(1, math.ceil((x1 - x0) / paso)), max(1, math.ceil((y1 - y0) / paso))
    return Affine(paso, 0, x0, 0, -paso, y1), alto, ancho


def _leer_tesela(url: str, destino: np.ndarray, tr: Any) -> bool:
    """Pega en `destino` (64, alto, ancho) lo que la tesela cubre de la rejilla. True si aportó algo."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    alto, ancho = destino.shape[1:]
    entorno = {**_eng()._GDAL_ENV, "GDAL_HTTP_MULTIRANGE": "YES", "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES"}
    with rasterio.Env(**entorno), rasterio.open(url) as src:
        t, ancho_src, alto_src = src.transform, src.width, src.height   # sur-arriba: t.e > 0, origen SUROESTE
    paso = tr.a
    gx0, gy1 = tr.c, tr.f
    gx1, gy0 = gx0 + ancho * paso, gy1 - alto * paso
    ix0, ix1 = max(gx0, t.c), min(gx1, t.c + ancho_src * t.a)
    iy0, iy1 = max(gy0, t.f), min(gy1, t.f + alto_src * t.e)
    if ix0 >= ix1 or iy0 >= iy1:
        return False
    c0, c1 = round((ix0 - gx0) / paso), round((ix1 - gx0) / paso)   # en la rejilla
    r0, r1 = round((gy1 - iy1) / paso), round((gy1 - iy0) / paso)
    ventana = Window(round((ix0 - t.c) / t.a), round((iy0 - t.f) / t.e),
                     round((ix1 - ix0) / t.a), round((iy1 - iy0) / t.e))
    forma = (r1 - r0, c1 - c0)

    def _tramo(bandas: list[int]) -> np.ndarray:
        # un dataset POR HILO: un handle de rasterio/GDAL compartido entre hilos revienta (segfault)
        with rasterio.Env(**entorno), rasterio.open(url) as propio:
            return propio.read(bandas, window=ventana, out_shape=(len(bandas), *forma),
                               resampling=Resampling.nearest)

    grupos = [list(range(i + 1, i + 1 + DIMS // HILOS)) for i in range(0, DIMS, DIMS // HILOS)]
    with ThreadPoolExecutor(max_workers=HILOS) as pool:
        partes = list(pool.map(_tramo, grupos))
    destino[:, r0:r1, c0:c1] = np.concatenate(partes)[:, ::-1]   # sur-arriba → norte-arriba
    return True


def leer(bbox: tuple, anio: int, lado_max: int = LADO_MAX) -> Embeddings:
    eng = _eng()
    if anio not in ANIOS:
        raise eng.ImageryError(f"AlphaEarth tiene años {ANIOS.start}–{ANIOS.stop - 1} (pediste {anio})")
    teselas = teselas_de(bbox, anio)
    if not teselas:
        raise eng.ImageryError(f"AlphaEarth no tiene datos de {anio} para esta zona")
    zonas = {t["crs"] for t in teselas}
    if len(zonas) > 1:
        raise eng.ImageryError(f"el AOI cruza zonas UTM ({', '.join(sorted(zonas))}): divídelo por zona")
    crs = zonas.pop()
    tr, alto, ancho = _rejilla(bbox, crs, lado_max)
    crudo = np.full((DIMS, alto, ancho), -128, dtype="int8")
    usadas = []
    for t in teselas:
        try:
            if _leer_tesela(t["url"], crudo, tr):
                usadas.append(t["url"].rsplit("/", 1)[-1])
        except Exception as exc:
            raise eng.ImageryError(f"no se pudo leer AlphaEarth {anio}: {str(exc)[:160]}") from exc
    return Embeddings(crudo, tr, crs, anio, usadas)


def coseno_con(emb: Embeddings, vector: np.ndarray, tramo: int = 256) -> np.ndarray:
    """Similitud coseno de cada píxel con `vector` (los dos de norma ~1: es el producto punto)."""
    alto = emb.crudo.shape[1]
    out = np.full(emb.crudo.shape[1:], np.nan, dtype="float32")
    v = vector / max(1e-9, float(np.linalg.norm(vector)))
    for r in range(0, alto, tramo):
        out[r:r + tramo] = np.tensordot(v, emb.vectores(slice(r, r + tramo)), axes=1)
    out[~emb.valido] = np.nan
    return out


def coseno_entre(a: Embeddings, b: Embeddings, tramo: int = 256) -> np.ndarray:
    """Similitud coseno píxel a píxel entre dos años de la MISMA rejilla."""
    out = np.full(a.crudo.shape[1:], np.nan, dtype="float32")
    for r in range(0, a.crudo.shape[1], tramo):
        s = slice(r, r + tramo)
        out[s] = (a.vectores(s) * b.vectores(s)).sum(axis=0)
    out[~(a.valido & b.valido)] = np.nan
    return out


def ha_px(emb: Embeddings) -> float:
    return abs(emb.transform.a * emb.transform.e) / 1e4
