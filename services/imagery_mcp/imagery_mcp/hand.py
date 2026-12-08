"""HAND («Height Above Nearest Drainage», Rennó et al. 2008; Nobre et al. 2011): cuánto está un píxel
por encima del cauce al que drena. Un terreno a decenas de metros sobre su cauce no se inunda por
desborde aunque el radar lo vea oscuro (sombra, pavimento liso, suelo seco): es la máscara que la
práctica UN-SPIDER recomienda junto a la pendiente para el mapa de inundación con Sentinel-1.

Sobre el DEM Copernicus GLO-30 con las primitivas de `hidrologia` (relleno, D8, acumulación): los
cauces son los píxeles con más de `umbral_km2` aguas arriba; cada píxel toma la altura del primer
cauce que encuentra bajando (o de la salida de la ventana si no cruza ninguno).
"""

from __future__ import annotations

from typing import Any

import numpy as np

from imagery_mcp import hidrologia, terreno

#: Lado máximo (px) del DEM para el HAND: ~40 m en 25 km, la resolución habitual de los productos HAND
#: (30–90 m) y lo que cabe en segundos con el relleno en Python puro.
MAX_PX = 800
#: Margen alrededor del AOI (fracción del lado): la salida de la ventana cuenta como cauce y daría HAND
#: falsamente bajo en el borde; con margen, el borde del AOI ve sus cauces reales.
MARGEN = 0.2
#: Área aguas arriba (km²) desde la que un píxel es cauce.
UMBRAL_KM2 = 1.0


def hand(dem: np.ndarray, dx: float, dy: float, umbral_km2: float = UMBRAL_KM2) -> np.ndarray:
    """Altura (m) de cada píxel sobre el cauce al que drena; NaN donde el DEM no tiene dato."""
    lleno = hidrologia.rellenar(dem)
    receptor = hidrologia.direcciones(lleno, dx, dy)
    acc = hidrologia.acumulacion(lleno, receptor)
    cauce = (acc.ravel() * dx * dy / 1e6) >= umbral_km2
    z = lleno.ravel()
    drena = np.arange(z.size)
    rec = receptor.tolist()
    d = drena.tolist()
    es_cauce = cauce.tolist()
    # de lo más bajo a lo más alto: el receptor (más bajo tras el relleno) ya tiene su cauce
    for i in np.argsort(np.nan_to_num(z, nan=np.inf), kind="stable").tolist():
        j = rec[i]
        if not es_cauce[i] and j != i:
            d[i] = d[j]
    alto = z - z[np.asarray(d)]
    alto[~np.isfinite(dem.ravel())] = np.nan
    return np.maximum(alto, 0.0).reshape(dem.shape).astype("float32")


def _a_rejilla(arr: np.ndarray, t: Any, rejilla: Any) -> np.ndarray:
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    out = np.full(rejilla.data.shape, np.nan, dtype="float32")
    reproject(arr.astype("float32"), out, src_transform=t, src_crs="EPSG:4326", dst_transform=rejilla.transform,
              dst_crs=rejilla.crs, resampling=Resampling.bilinear, src_nodata=np.nan, dst_nodata=np.nan)
    return out


def relieve_en(rejilla: Any, bbox: tuple) -> tuple[np.ndarray, np.ndarray]:
    """Pendiente (°) y HAND (m) en la rejilla del radar, de UNA lectura del DEM (≤ MAX_PX, con margen)."""
    minx, miny, maxx, maxy = bbox
    mx, my = (maxx - minx) * MARGEN, (maxy - miny) * MARGEN
    dem, t, (dx, dy) = terreno.leer_zona((minx - mx, miny - my, maxx + mx, maxy + my), max_px=MAX_PX)
    return _a_rejilla(terreno.pendiente(dem, dx, dy), t, rejilla), _a_rejilla(hand(dem, dx, dy), t, rejilla)
