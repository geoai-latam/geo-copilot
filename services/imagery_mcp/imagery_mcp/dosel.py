"""ALTURA DEL DOSEL con el CHMv2 de Meta y WRI (2026): un modelo DINOv3 entrenado con lidar, a ~1,2 m por píxel,
en teselas COG de quadkey nivel 10 (EPSG:3857, uint8 en metros, sin firma en S3). CC BY 4.0.

Se lee con un WarpedVRT a una rejilla 3857 cuyo paso crece con el área (1,2 m en un predio; más grueso en
una vereda), así GDAL usa las overviews del COG y la lectura no depende del tamaño. Promedio al reducir.

HECHOS: altura media y percentiles, hectáreas por clase de altura y sobre un umbral (5 m es el de bosque de
la FAO), fecha de las imágenes fuente. Avisos del productor: el agua sale como 0 m válido (no hay máscara
de agua aquí: un AOI con ciénagas baja la media) y la altura es del modelo, no medida en campo.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from imagery_mcp import lienzo
from imagery_mcp.aoi import aoi_bbox, check_lado

BASE = "https://dataforgood-fb-data.s3.amazonaws.com/forests/v2/global/dinov3_global_chm_v2_ml3"
NIVEL = 10
PASO_NATIVO = 1.1943285669559316   # m (3857) del nivel 10 a 256·128 px
MAX_LADO = 3000
NODATA = 255
CLASES_M = (0, 2, 5, 10, 20, 30)
FUENTE = {"fuente": "Meta y World Resources Institute (WRI), Canopy Height Maps v2 (CHMv2)",
          "licencia": "CC BY 4.0",
          "cita": "Meta and World Resources Institute (WRI) - 2026. Version 2 High Resolution Canopy Height Maps "
                  "(CHMv2). https://registry.opendata.aws/dataforgood-fb-forestsv2/"}


def _eng():
    from imagery_mcp import engine

    return engine


def _xy(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    lat = max(-85.0511, min(85.0511, lat))
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def quadkey(x: int, y: int, z: int = NIVEL) -> str:
    return "".join(str(((x >> i) & 1) + 2 * ((y >> i) & 1)) for i in range(z - 1, -1, -1))


def quadkeys(bbox: tuple) -> list[str]:
    x0, y0 = _xy(bbox[0], bbox[3], NIVEL)
    x1, y1 = _xy(bbox[2], bbox[1], NIVEL)
    return [quadkey(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]


def rejilla(bbox: tuple) -> tuple[Any, int, int]:
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    x0, y0, x1, y1 = transform_bounds("EPSG:4326", "EPSG:3857", *bbox)
    paso = max(PASO_NATIVO, max(x1 - x0, y1 - y0) / MAX_LADO)
    return from_origin(x0, y1, paso, paso), max(1, math.ceil((y1 - y0) / paso)), max(1, math.ceil((x1 - x0) / paso))


def nivel_overview(paso: float, factores: tuple[int, ...] = (2, 4, 8, 16, 32, 64)) -> int | None:
    """El nivel de overview más grueso que no sea más grueso que el paso pedido (None = resolución nativa).
    El WarpedVRT NO elige overviews solo: sin esto leía teselas de 32.768 px enteras (Mocoa: > 180 s)."""
    nivel = None
    for i, f in enumerate(factores):
        if PASO_NATIVO * f <= paso:
            nivel = i
    return nivel


def _leer_tesela(qk: str, tr: Any, alto: int, ancho: int) -> np.ndarray | None:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.vrt import WarpedVRT

    try:
        nivel = nivel_overview(abs(tr.a))
        extra = {} if nivel is None else {"overview_level": nivel}
        with rasterio.Env(**_eng()._GDAL_ENV), rasterio.open(f"{BASE}/chm/{qk}.tif", **extra) as src, WarpedVRT(
                src, crs="EPSG:3857", transform=tr, width=ancho, height=alto, resampling=Resampling.average,
                src_nodata=NODATA, nodata=NODATA) as vrt:
            return vrt.read(1)
    except RasterioIOError as exc:
        if any(s in str(exc) for s in ("404", "403", "No such file", "not recognized")):
            return None   # tesela inexistente: mar o fuera de la cobertura del producto
        raise _eng().ImageryError(f"no se pudo leer la tesela CHM {qk}: {str(exc)[:140]}") from exc


def leer(bbox: tuple) -> dict[str, Any]:
    tr, alto, ancho = rejilla(bbox)
    qks = quadkeys(bbox)
    with ThreadPoolExecutor(max_workers=min(8, 2 * len(qks))) as pool:
        partes = list(pool.map(lambda q: _leer_tesela(q, tr, alto, ancho), qks))
    altura = np.full((alto, ancho), NODATA, dtype="uint8")
    for p in partes:
        if p is not None:
            altura = np.where(altura == NODATA, p, altura)
    return {"altura": altura, "transform": tr, "alto": alto, "ancho": ancho, "quadkeys": qks,
            "teselas_leidas": sum(p is not None for p in partes)}


def ha_por_fila(tr: Any, alto: int) -> np.ndarray:
    """Hectáreas reales de un píxel 3857 en cada fila (Mercator agranda por 1/cos²(lat))."""
    y = tr.f + (np.arange(alto) + 0.5) * tr.e
    lat = np.degrees(np.arctan(np.sinh(y / 6378137.0)))
    return ((abs(tr.a) * np.cos(np.radians(lat))) * (abs(tr.e) * np.cos(np.radians(lat))) / 1e4)[:, None]


def _mascara(aoi: dict, tr: Any, forma: tuple[int, int]) -> np.ndarray:
    from rasterio.features import geometry_mask
    from rasterio.warp import transform_geom

    from imagery_mcp.aoi import geometrias

    # antes una FeatureCollection medía el RECUADRO entero sin avisar
    poligonos = [transform_geom("EPSG:4326", "EPSG:3857", g) for g in geometrias(aoi)
                 if g.get("type") in ("Polygon", "MultiPolygon")]
    if not poligonos:
        return np.ones(forma, dtype=bool)
    return geometry_mask(poligonos, out_shape=forma, transform=tr, invert=True, all_touched=True)


def _clases(h: np.ndarray, ha: np.ndarray) -> list[dict]:
    bordes = (*CLASES_M, 10_000)
    return [{"clase_m": f"{a}–{b}" if b < 10_000 else f"≥{a}", "ha": round(float(ha[(h >= a) & (h < b)].sum()), 2)}
            for a, b in zip(bordes[:-1], bordes[1:], strict=True)]


def run_canopy_height(aoi_geojson: dict, limits: Any, *, min_height_m: float = 5.0) -> dict:
    eng = _eng()
    bbox = aoi_bbox(aoi_geojson)
    check_lado(bbox, 1.0, "la altura del dosel")
    d = leer(bbox)
    if not d["teselas_leidas"]:
        raise eng.ImageryError("el CHMv2 no tiene teselas en esta zona (mar o fuera de cobertura)")
    tr, h = d["transform"], d["altura"]
    dentro = _mascara(aoi_geojson, tr, h.shape)
    valido = dentro & (h != NODATA)
    if not valido.any():
        raise eng.ImageryError("no hay píxeles de altura válidos dentro del AOI")
    ha = np.broadcast_to(ha_por_fila(tr, d["alto"]), h.shape)[valido]
    hv = h[valido].astype("float32")
    sobre = hv >= float(min_height_m)
    mapa = np.where(valido, h, np.nan).astype("float32")
    ident = lienzo.guardar(mapa, tr, "EPSG:3857")
    return {
        "metros_por_pixel": round(abs(tr.a) * math.cos(math.radians((bbox[1] + bbox[3]) / 2)), 2),
        "aoi_valido_ha": round(float(ha.sum()), 2),
        "pct_sin_dato": round(100.0 * (1 - float(valido.sum()) / max(1, int(dentro.sum()))), 2),   # huecos de la fuente
        "altura_m": {"media": round(float(np.average(hv, weights=ha)), 2),
                     **{f"p{p}": round(float(np.percentile(hv, p)), 1) for p in (50, 90, 98, 99)}},
        # sin «max»: el modelo da píxeles sueltos de 100+ m (Mocoa: 113 m), un artefacto; p99 es robusto
        "umbral_m": float(min_height_m), "ha_sobre_umbral": round(float(ha[sobre].sum()), 2),
        "pct_sobre_umbral": round(100.0 * float(ha[sobre].sum() / ha.sum()), 2),
        "ha_por_clase_de_altura": _clases(hv, ha),
        # la fecha de cada polígono de imagen está en un GeoJSON por tesela de ~20 MB: no se baja, se señala
        "fecha_imagenes": {"nota": "las imágenes fuente son de fechas variadas (en tres zonas de Colombia "
                                   "iban de 2003 a 2019): la fecha por polígono está en estos GeoJSON", "metadatos": [f"{BASE}/metadata/{q}.geojson"
                                                                                  for q in d["quadkeys"]]},
        "teselas": d["quadkeys"], "avisos": ["el agua sale como 0 m (no hay máscara de agua): ciénagas y ríos bajan "
                                             "la media", "altura estimada por un modelo desde imágenes, no medida"],
        **FUENTE,
        "raster": {"url_template": lienzo.url_teselas(ident, (0, 40), "viridis"), "rescale": [0, 40],
                   "colormap": "viridis", "bounds": list(bbox)},
    }
