"""LIENZO de resultados ráster: lo que el servicio CALCULA (fórmula libre, compuestos sin nubes,
embeddings, quemas, inundación…) no es una banda de una escena del catálogo, así que no lo pueden
servir las teselas por escena. Se guarda como GeoTIFF (float32, NaN = sin dato) con TTL y se sirve
como teselas XYZ:

    /tiles-res/{id}/{z}/{x}/{y}.png?rescale=lo,hi&colormap=nombre

El id es un uuid opaco (no se adivina el de otro) y la ruta exige el mismo Bearer que las tools.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any

import numpy as np

TTL_S = 6 * 3600
DIR = os.environ.get("IMAGERY_LIENZO_DIR") or os.path.join(tempfile.gettempdir(), "imagery-lienzo")
PREFIJO = "/tiles-res/"
_ID = re.compile(r"^[0-9a-f]{32}$")
#: Rampas admitidas (de rio-tiler). Las categóricas se leen con vecino más próximo.
COLORMAPS = ("rdylgn", "rdylgn_r", "rdbu", "rdbu_r", "viridis", "magma", "greys", "ylorrd", "blues",
             "reds", "spectral", "tab10", "rgb")
CATEGORICAS = ("tab10",)
_candado = threading.Lock()


def guardar(data: np.ndarray, transform: Any, crs: Any, categorica: bool = False) -> str:
    """Guarda el ráster (2D, o (3, H, W) para color: se pinta con colormap="rgb") y devuelve su id.
    NaN = sin dato (transparente en las teselas). `categorica`: clases (no promediables) → overviews
    por MODA; promediadas mezclaban clases y teñían todo de una al alejarse."""
    import rasterio

    os.makedirs(DIR, exist_ok=True)
    _purgar()
    ident = uuid.uuid4().hex
    arr = np.asarray(data, dtype="float32")
    arr = arr if arr.ndim == 3 else arr[None]
    tipo, nodata = "float32", float("nan")
    if categorica:   # uint8 con nodata 255: la MODA de GDAL no respeta un nodata NaN (devolvía 0)
        arr = np.where(np.isfinite(arr), arr, 255).astype("uint8")
        tipo, nodata = "uint8", 255
    perfil = {"driver": "GTiff", "height": arr.shape[1], "width": arr.shape[2], "count": arr.shape[0],
              "dtype": tipo, "crs": crs, "transform": transform, "nodata": nodata, "compress": "deflate"}
    if min(arr.shape[1:]) >= 256:
        perfil.update(tiled=True, blockxsize=256, blockysize=256)
    with rasterio.open(ruta_de(ident), "w", **perfil) as dst:
        dst.write(arr)
        niveles = [f for f in (2, 4, 8, 16) if max(arr.shape[1:]) // f >= 256]
        if niveles:
            metodo = rasterio.enums.Resampling.mode if categorica else rasterio.enums.Resampling.average
            dst.build_overviews(niveles, metodo)
    return ident


def ruta_de(ident: str) -> str:
    return os.path.join(DIR, f"{ident}.tif")


def _purgar() -> None:
    with _candado:
        limite = time.time() - TTL_S
        for nombre in os.listdir(DIR):
            try:
                if os.path.getmtime(os.path.join(DIR, nombre)) < limite:
                    os.remove(os.path.join(DIR, nombre))
            except OSError:
                continue


def url_teselas(ident: str, rescale: tuple[float, float], colormap: str) -> str:
    return f"{PREFIJO}{ident}/{{z}}/{{x}}/{{y}}.png?rescale={rescale[0]:g},{rescale[1]:g}&colormap={colormap}"


def parse_ruta(path: str) -> tuple[str, int, int, int] | None:
    """``/tiles-res/{id}/{z}/{x}/{y}.png`` → (id, z, x, y)."""
    if not path.startswith(PREFIJO):
        return None
    partes = path[len(PREFIJO):].split("/")
    if len(partes) != 4 or not _ID.match(partes[0]) or not partes[3].endswith(".png"):
        return None
    try:
        z, x, y = int(partes[1]), int(partes[2]), int(partes[3][:-4])
    except ValueError:
        return None
    return (partes[0], z, x, y) if 0 <= z <= 22 and 0 <= x < 2 ** z and 0 <= y < 2 ** z else None


def colormap_de(scope: dict) -> str:
    from urllib.parse import parse_qs

    nombre = (parse_qs(scope.get("query_string", b"").decode()).get("colormap") or ["viridis"])[0]
    return nombre if nombre in COLORMAPS else "viridis"


class LienzoTiles:
    """Teselas PNG de los resultados guardados, con caché LRU propia."""

    def __init__(self, capacidad: int = 512):
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._capacidad = capacidad
        self._lock = threading.Lock()

    def render(self, ident: str, z: int, x: int, y: int, rescale: tuple[float, float], colormap: str) -> bytes:
        """KeyError si el resultado no existe (venció el TTL o nunca existió)."""
        key = f"{ident}/{z}/{x}/{y}/{rescale[0]:g}_{rescale[1]:g}/{colormap}"
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        if not os.path.isfile(ruta_de(ident)):
            raise KeyError(ident)
        png = self._pintar(ident, z, x, y, rescale, colormap)
        with self._lock:
            self._cache[key] = png
            while len(self._cache) > self._capacidad:
                self._cache.popitem(last=False)
        return png

    @staticmethod
    def _pintar(ident: str, z: int, x: int, y: int, rescale: tuple[float, float], colormap: str) -> bytes:
        from rio_tiler.colormap import cmap
        from rio_tiler.errors import TileOutsideBounds
        from rio_tiler.io import Reader
        from rio_tiler.models import ImageData

        from imagery_mcp.tiles_render import _TRANSPARENT_PNG

        metodo = "nearest" if colormap in CATEGORICAS else "bilinear"
        try:
            with Reader(ruta_de(ident)) as src:
                img = src.tile(x, y, z, tilesize=256, resampling_method=metodo)
        except TileOutsideBounds:
            return _TRANSPARENT_PNG
        valores = img.data.astype("float64")
        valido = (img.mask != 0) & np.isfinite(valores).all(axis=0)
        if not valido.any():
            return _TRANSPARENT_PNG
        lo, hi = rescale
        if colormap == "rgb" and valores.shape[0] == 3:
            rgb = (np.clip((np.nan_to_num(valores) - lo) / max(1e-9, hi - lo), 0, 1) * 255).astype("uint8")
            return ImageData(np.ma.MaskedArray(rgb, mask=np.broadcast_to(~valido, rgb.shape))).render(img_format="PNG")
        valores = valores[0]
        if colormap in CATEGORICAS:   # clase i → centro de su franja: tab10 reparte 10 colores en 256 entradas
            gris = (np.clip(np.nan_to_num(valores), 0, 9) * 25.6 + 12.8).astype("uint8")
        else:
            gris = (np.clip((np.nan_to_num(valores) - lo) / max(1e-9, hi - lo), 0, 1) * 255).astype("uint8")
        return ImageData(np.ma.MaskedArray(gris[None], mask=~valido[None])).render(
            img_format="PNG", colormap=cmap.get("viridis" if colormap == "rgb" else colormap))


#: los colores de tab10 en el centro de cada franja (lo que pinta `/tiles-res` para la clase i)
TAB10 = ("#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf")


def leyenda_categorias(campo: str, items: list[dict]) -> dict:
    """Leyenda de un raster de clases tab10: `items` con su color y `clases` ({valor, etiqueta, color}), que es
    lo que dibuja la leyenda de la app. Sin color, la capa de bosque salía en el mapa sin explicar sus colores."""
    con_color = [{**it, "color": TAB10[int(it["index"]) % len(TAB10)]} for it in items]
    return {"type": "categories", "field": campo, "items": con_color,
            "clases": [{"valor": int(it["index"]), "etiqueta": str(it["label"]), "color": it["color"]} for it in con_color]}
