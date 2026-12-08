"""SEVERIDAD DE QUEMA (dNBR): NBR antes − NBR después del fuego, sobre un par de escenas comparables, y
las hectáreas por clase de severidad de USGS (Key & Benson 2006, FIREMON).

El par lo da `imagery_find_pairs` (misma tesela/órbita, poca nube, misma época del año) o el que pase
el agente. Se declaran también el RBR (dNBR relativo, Parks et al. 2014: compara mejor entre
vegetaciones de distinta densidad, como páramo y bosque) y los píxeles sin dato en alguna de las dos.

Las clases son las de la literatura, no un juicio: un dNBR alto en un cultivo cosechado o en un
deslizamiento también sale «quemado». El agente lo cruza con focos de calor (NASA FIRMS) o alertas.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from imagery_mcp import lienzo
from imagery_mcp.aoi import aoi_bbox, check_aoi, dentro_del_aoi
from imagery_mcp.lectura import leer_bandas

#: (límite inferior, clase) en orden; la última clase va hasta +∞. Key & Benson (2006), tabla de USGS.
CLASES = (
    (-np.inf, "rebrote alto"), (-0.25, "rebrote bajo"), (-0.1, "sin quemar"), (0.1, "severidad baja"),
    (0.27, "moderada-baja"), (0.44, "moderada-alta"), (0.66, "severidad alta"),
)
QUEMADO_DESDE = 0.1
REFERENCIA = "Key & Benson (2006), FIREMON Landscape Assessment; RBR: Parks et al. (2014)"


def _eng():
    from imagery_mcp import engine

    return engine


def _nbr(provider: Any, scene: Any, bbox: Any, limits: Any) -> tuple[np.ndarray, Any]:
    leidas = leer_bandas(provider, scene, ["nir", "swir22"], bbox, limits, max_lado_px=2000)
    nir, swir = leidas.valores["nir"], leidas.valores["swir22"]
    with np.errstate(divide="ignore", invalid="ignore"):
        nbr = (nir - swir) / (nir + swir)
    nbr[~np.isfinite(nbr)] = np.nan
    return nbr, _eng().BandWindow(nbr, leidas.transform, leidas.crs, bbox)


def _escena(provider: Any, scene_id: str, collection: str | None) -> Any:
    return _eng()._filter_requested_scene(provider, [], scene_id, collection)[0]


def _par(provider: Any, aoi: dict, limits: Any, event_date: str | None, scene_a: str | None,
         scene_b: str | None, collection: str | None, max_cloud_pct: float | None) -> tuple[Any, Any, dict | None]:
    """Las dos escenas: las pedidas o, con solo la fecha del fuego, el mejor par de imagery_find_pairs."""
    eng = _eng()
    if scene_a and scene_b:
        return _escena(provider, scene_a, collection), _escena(provider, scene_b, collection), None
    if not event_date:
        raise eng.ImageryError("pasa la fecha del incendio (event_date) o las dos escenas (scene_a y scene_b)")
    from imagery_mcp.pares import run_find_pairs

    pares = run_find_pairs(provider, aoi, event_date, limits, days_before=90, days_after=60,
                           max_cloud_pct=max_cloud_pct, collection=collection, n=1)
    if not pares["pares"]:
        raise eng.ImageryError(f"no hay un par de escenas para medir la quema: {pares['sin_pares']}")
    p = pares["pares"][0]
    return _escena(provider, p["scene_a"], collection), _escena(provider, p["scene_b"], collection), p


def _offset_fenologico(dnbr: np.ndarray) -> dict | None:
    """dNBR típico de lo NO quemado (mediana del AOI): el cambio de la estación (pasto que se seca,
    cosechas) que el dNBR suma a todo el AOI. Restarlo (Key 2006, «dNBR offset») evita contar como
    quema baja lo que es fenología. Sin perímetro del fuego, la mediana solo vale si ardió < 50 %."""
    validos = dnbr[np.isfinite(dnbr)]
    if validos.size == 0:
        return None
    return {"dnbr": round(float(np.median(validos)), 4),
            "supuesto": "la mediana del AOI representa lo no quemado (válido si ardió menos de la mitad)"}


def clases_ha(dnbr: np.ndarray, ha_px: float) -> list[dict]:
    validos = dnbr[np.isfinite(dnbr)]
    limites = [lo for lo, _ in CLASES] + [np.inf]
    filas = []
    for (lo, nombre), hi in zip(CLASES, limites[1:], strict=True):
        n = int(((validos >= lo) & (validos < hi)).sum())
        filas.append({"clase": nombre, "dnbr_desde": None if lo == -np.inf else lo,
                      "dnbr_hasta": None if hi == np.inf else hi, "ha": round(n * ha_px, 2),
                      "pct": round(100.0 * n / max(1, validos.size), 1)})
    return filas


def run_burn_severity(provider: Any, aoi_geojson: dict, limits: Any, *, event_date: str | None = None,
                      scene_a: str | None = None, scene_b: str | None = None, collection: str | None = None,
                      max_cloud_pct: float | None = None) -> dict:
    from imagery_mcp.radiometria import radiometry

    eng = _eng()
    bbox = aoi_bbox(aoi_geojson)
    check_aoi(bbox, limits)
    antes, despues, par = _par(provider, aoi_geojson, limits, event_date, scene_a, scene_b, collection,
                               max_cloud_pct)
    if antes.id == despues.id:
        raise eng.ImageryError("las dos escenas son la misma: no hay antes y después")
    if radiometry(antes) != radiometry(despues):
        raise eng.ImageryError("las dos escenas no son radiométricamente comparables (versiones de procesamiento distintas)")
    nbr_a, win_a = _nbr(provider, antes, bbox, limits)
    nbr_b, win_b = _nbr(provider, despues, bbox, limits)
    if nbr_b.shape != nbr_a.shape or win_b.transform != win_a.transform or win_b.crs != win_a.crs:
        nbr_b = eng.reproject_like(win_b, win_a).data
    dentro = dentro_del_aoi((nbr_a - nbr_b).shape, aoi_geojson, win_a.transform, win_a.crs)
    dnbr = np.where(dentro, nbr_a - nbr_b, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        rbr = dnbr / (nbr_a + 1.001)
    ha_px = abs(win_a.transform.a * win_a.transform.e) / 1e4
    clases = clases_ha(dnbr, ha_px)
    quemado = np.isfinite(dnbr) & (dnbr >= QUEMADO_DESDE)
    offset = _offset_fenologico(dnbr)
    ident = lienzo.guardar(dnbr, win_a.transform, win_a.crs)
    return {
        "metodo": "dNBR = NBR(antes) − NBR(después), NBR = (nir − swir22)/(nir + swir22)", "referencia": REFERENCIA,
        "escena_antes": {"id": antes.id, "fecha": str(antes.datetime)[:10], "nubes_pct": round(antes.cloud_pct, 1)},
        "escena_despues": {"id": despues.id, "fecha": str(despues.datetime)[:10], "nubes_pct": round(despues.cloud_pct, 1)},
        "par_elegido_automaticamente": par,
        "clases": clases,
        "ha_quemadas": round(float(quemado.sum()) * ha_px, 2), "umbral_quemado_dnbr": QUEMADO_DESDE,
        "ha_px": round(ha_px, 4), "px_sin_dato_pct": round(100.0 * float((~np.isfinite(dnbr[dentro])).mean()), 1),   # dentro del polígono
        "dnbr_stats": eng.array_stats(dnbr) if np.isfinite(dnbr).any() else None,
        "offset_fenologico": offset,
        "ha_quemadas_tras_offset": None if offset is None else round(
            float((np.isfinite(dnbr) & (dnbr - offset["dnbr"] >= QUEMADO_DESDE)).sum()) * ha_px, 2),
        "rbr_media_en_quemado": round(float(np.nanmean(rbr[quemado])), 4) if quemado.any() else None,
        "advertencia": "dNBR alto también sale en cosechas, deslizamientos o inundaciones: cruzar con focos de calor",
        "raster": {"url_template": lienzo.url_teselas(ident, (-0.25, 0.9), "ylorrd"), "rescale": [-0.25, 0.9],
                   "colormap": "ylorrd", "bounds": eng._window_bounds4326(win_a, bbox)},
    }
