"""CRECIMIENTO URBANO con GHS-BUILT-S R2023A del JRC (Global Human Settlement Layer): metros cuadrados
CONSTRUIDOS por celda de 3″ (~90 m), cada 5 años de 1975 a 2030, en COG globales del bucket público del JRC.
Las épocas 1975–2020 salen de Landsat y Sentinel-2; 2025 y 2030 son PROYECCIONES del modelo, y se marcan.

Open Buildings 2.5D Temporal de Google (anual 2016–2023, 4 m) sería más fino, pero solo se sirve por Earth
Engine o por un colab de descarga: no hay COG leíble por ventanas, así que no entra.

HECHOS: hectáreas construidas por época dentro del AOI, % del área, el cambio entre dos años pedidos (ha,
%, tasa anual compuesta) y un mapa de dónde creció. Qué significa (expansión, densificación) lo decide el agente.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from imagery_mcp import lienzo
from imagery_mcp.aoi import aoi_bbox, check_lado

URL = ("https://jrc-ghsl.s3.eu-central-1.amazonaws.com/ghs-built-s/r2023a/4326/3asec/{e}/"
       "GHS_BUILT_S_E{e}_GLOBE_R2023A_4326_3ss_V1_0.tif")
EPOCAS = tuple(range(1975, 2031, 5))
ULTIMA_OBSERVADA = 2020
FUENTE = {"fuente": "JRC Global Human Settlement Layer, GHS-BUILT-S R2023A (3 segundos de arco)",
          "licencia": "Datos abiertos de la Comisión Europea (Decisión 2011/833/UE), con atribución",
          "cita": "Pesaresi M., Politis P. (2023): GHS-BUILT-S R2023A - GHS built-up surface grid, derived from "
                  "Sentinel2 composite and Landsat, multitemporal (1975-2030). European Commission, JRC. "
                  "doi:10.2905/9F06F36F-4B11-47EC-ABB0-4F8B7B1D72EA"}


def _eng():
    from imagery_mcp import engine

    return engine


def leer_epoca(epoca: int, bbox: tuple) -> tuple[np.ndarray, Any]:
    import rasterio
    from rasterio.windows import from_bounds

    with rasterio.Env(**_eng()._GDAL_ENV), rasterio.open(URL.format(e=epoca)) as src:
        ventana = from_bounds(*bbox, src.transform).round_offsets().round_lengths()
        return src.read(1, window=ventana, boundless=True, fill_value=0), src.window_transform(ventana)


def leer(bbox: tuple) -> tuple[dict[int, np.ndarray], Any]:
    with ThreadPoolExecutor(max_workers=len(EPOCAS)) as pool:
        partes = dict(zip(EPOCAS, pool.map(lambda e: leer_epoca(e, bbox), EPOCAS), strict=True))
    tr = partes[EPOCAS[0]][1]
    return {e: p[0] for e, p in partes.items()}, tr


def _ha_celda(tr: Any, alto: int) -> np.ndarray:
    lat = tr.f + (np.arange(alto) + 0.5) * tr.e
    return (abs(tr.a) * 111_320.0 * np.cos(np.radians(lat)) * abs(tr.e) * 110_574.0 / 1e4)[:, None]


def _epoca(anio: int) -> int:
    eng = _eng()
    if int(anio) not in EPOCAS:
        raise eng.ImageryError(f"GHS-BUILT-S tiene épocas cada 5 años: {', '.join(map(str, EPOCAS))}")
    return int(anio)


def run_urban_growth(aoi_geojson: dict, limits: Any, *, year_a: int = 2000, year_b: int = 2020) -> dict:
    from imagery_mcp.terreno import mascara_aoi

    eng = _eng()
    a, b = _epoca(year_a), _epoca(year_b)
    if a >= b:
        raise eng.ImageryError("year_a debe ser anterior a year_b")
    bbox = aoi_bbox(aoi_geojson)
    check_lado(bbox, 2.0, "el crecimiento urbano")
    capas, tr = leer(bbox)
    forma = capas[a].shape
    dentro = mascara_aoi(aoi_geojson, forma, tr)
    aoi_ha = float((np.broadcast_to(_ha_celda(tr, forma[0]), forma) * dentro).sum())
    serie = [{"anio": e, "construido_ha": round(float(capas[e][dentro].sum()) / 1e4, 2),
              "pct_del_area": round(100.0 * float(capas[e][dentro].sum()) / 1e4 / max(aoi_ha, 1e-9), 2),
              "tipo": "observado" if e <= ULTIMA_OBSERVADA else "proyectado"} for e in EPOCAS]
    ha_a, ha_b = (next(s["construido_ha"] for s in serie if s["anio"] == x) for x in (a, b))
    delta = (capas[b].astype("float32") - capas[a].astype("float32"))
    # solo lo que creció: sin crecimiento (o con pérdida) queda transparente para ver el mapa base
    ident = lienzo.guardar(np.where(dentro & (delta > 0), delta, np.nan).astype("float32"), tr, "EPSG:4326")
    return {
        "aoi_ha": round(aoi_ha, 2), "metros_por_pixel": round(abs(tr.a) * 111_320 * math.cos(math.radians(bbox[1])), 1),
        "serie": serie,
        "cambio": {"desde": a, "hasta": b, "ha": round(ha_b - ha_a, 2),
                   "pct": round(100.0 * (ha_b - ha_a) / ha_a, 1) if ha_a else None,
                   "tasa_anual_pct": round(100.0 * ((ha_b / ha_a) ** (1 / (b - a)) - 1), 2) if ha_a else None,
                   "incluye_proyeccion": b > ULTIMA_OBSERVADA},
        "nota": "superficie construida (techos), no predios ni licencias; a 90 m un barrio denso y uno disperso "
                "se distinguen por los m² por celda, no por la forma",
        **FUENTE,
        "raster": {"url_template": lienzo.url_teselas(ident, (0, 4000), "reds"), "rescale": [0, 4000],
                   "colormap": "reds", "bounds": list(bbox)},
    }
