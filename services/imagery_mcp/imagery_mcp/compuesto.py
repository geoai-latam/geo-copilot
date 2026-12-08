"""COMPUESTO SIN NUBES: la mediana por píxel de varias escenas con la nube enmascarada. En los Andes,
el Pacífico y la Amazonía casi ninguna escena sola está despejada; la mediana de 6–12 fechas sí
(cada píxel toma lo que vio despejado). Sirve para un índice (NDVI, EVI…) o para el color real.

Hechos que dice: qué escenas entraron, cuántas observaciones tiene cada píxel, qué % del AOI quedó
con dato y cuánto cubría la MEJOR escena sola (para que se vea lo que ganó el compuesto).

Idea de `stac_temporal_composite` / `stac_mosaic` de chuk-mcp-stac (IBM, Apache-2.0); implementación
propia sobre la misma lectura de bandas que el resto del servicio.
"""

from __future__ import annotations

import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

import numpy as np

from imagery_mcp import bandmath, lienzo
from imagery_mcp.aoi import aoi_bbox, bbox_polygon, check_aoi
from imagery_mcp.lectura import leer_bandas
from imagery_mcp.series import elegir_fechas, expresion_de

MAX_ESCENAS = 12
LADO_INDICE = 1500
LADO_COLOR = 1000
MAX_DIAS = 366
COLOR = ("red", "green", "blue")


def _eng():
    from imagery_mcp import engine

    return engine


def _escenas(provider: Any, bbox: Any, d0: date, d1: date, nubes: float, collection: str | None,
             n: int) -> list:
    from imagery_mcp.operaciones import _con_coleccion

    encontradas = provider.search(bbox_polygon(bbox), d0.isoformat(), d1.isoformat(), nubes, 200,
                                  **_con_coleccion(collection))
    unicas, _ = elegir_fechas(encontradas, bbox)
    return sorted(unicas, key=lambda s: s.cloud_pct)[:n]


def _capa(provider: Any, scene: Any, producto: str, bbox: Any, limits: Any) -> Any:
    """Una escena → BandWindow con el índice (H, W) o el color (3, H, W) en su propia grilla."""
    eng = _eng()
    if producto == "true_color":
        leidas = leer_bandas(provider, scene, list(COLOR), bbox, limits, max_lado_px=LADO_COLOR)
        datos = np.stack([leidas.valores[b] for b in COLOR])
    else:
        expr, ficha = expresion_de(producto)
        arbol, usadas = bandmath.analizar(expr, set(_universo()))
        leidas = leer_bandas(provider, scene, usadas, bbox, limits, max_lado_px=LADO_INDICE)
        datos = bandmath.evaluar(arbol, leidas.valores)
        bandmath.fuera_de_dominio(datos, ficha.get("dominio"))
    return eng.BandWindow(datos, leidas.transform, leidas.crs, bbox)


def _alinear(capa: Any, ref: Any) -> np.ndarray:
    """La capa en la grilla de la de referencia (banda por banda si es color)."""
    eng = _eng()
    if capa.crs == ref.crs and capa.transform == ref.transform and capa.data.shape == ref.data.shape:
        return capa.data
    if capa.data.ndim == 2:
        return eng.reproject_like(capa, ref).data
    plano = eng.BandWindow(ref.data[0], ref.transform, ref.crs, ref.bounds4326)
    return np.stack([eng.reproject_like(eng.BandWindow(b, capa.transform, capa.crs, capa.bounds4326), plano).data
                     for b in capa.data])


def _valido(datos: np.ndarray) -> np.ndarray:
    """Píxeles con dato: en color, los que tienen las TRES bandas (NaN.all() sería True: no sirve)."""
    finitos = np.isfinite(datos)
    return finitos if datos.ndim == 2 else finitos.all(axis=0)


def _universo() -> set[str]:
    from imagery_mcp.tools_bandmath import UNIVERSO

    return UNIVERSO


def _periodo(date_from: str | None, date_to: str | None) -> tuple[date, date]:
    try:
        d1 = date.fromisoformat(date_to[:10]) if date_to else date.today()
        d0 = date.fromisoformat(date_from[:10]) if date_from else d1 - timedelta(days=90)
    except ValueError:
        raise _eng().ImageryError("fechas inválidas: usa YYYY-MM-DD") from None
    if not (0 < (d1 - d0).days <= MAX_DIAS):
        raise _eng().ImageryError("el periodo del compuesto va de 1 día a 1 año (date_from < date_to)")
    return d0, d1


def _leer_todas(provider: Any, escenas: list, producto: str, bbox: Any, limits: Any) -> tuple[list, list]:
    """Las capas de cada escena (en paralelo) y las escenas que fallaron (con su motivo)."""
    def _una(s):
        try:
            return s, _capa(provider, s, producto, bbox, limits), None
        except _eng().ImageryError as exc:
            return s, None, str(exc)[:160]

    with ThreadPoolExecutor(max_workers=3) as pool:
        res = list(pool.map(_una, escenas))
    return [(s, c) for s, c, e in res if c is not None], [{"escena": s.id, "error": e} for s, _, e in res if e]


def run_cloudfree_composite(provider: Any, aoi_geojson: dict, limits: Any, *, product: str = "true_color",
                            date_from: str | None = None, date_to: str | None = None,
                            max_cloud_pct: float = 80.0, collection: str | None = None,
                            max_scenes: int = 8) -> dict:
    eng = _eng()
    if product != "true_color":
        expresion_de(product)   # valida antes de buscar
    bbox = aoi_bbox(aoi_geojson)
    check_aoi(bbox, limits)
    d0, d1 = _periodo(date_from, date_to)
    escenas = _escenas(provider, bbox, d0, d1, max_cloud_pct, collection, max(2, min(int(max_scenes), MAX_ESCENAS)))
    if len(escenas) < 2:
        raise eng.ImageryError(f"hacen falta al menos 2 escenas entre {d0} y {d1} (hay {len(escenas)}): amplía el periodo")
    capas, fallidas = _leer_todas(provider, escenas, product, bbox, limits)
    if not capas:
        raise eng.ImageryError(f"no se pudo leer ninguna escena: {fallidas[:2]}")
    ref = capas[0][1]
    pila = np.stack([_alinear(c, ref) for _, c in capas])
    return _resultado(pila, ref, capas, fallidas, product, bbox, (d0, d1))


def _resultado(pila: np.ndarray, ref: Any, capas: list, fallidas: list, producto: str, bbox: Any,
               periodo: tuple[date, date]) -> dict:
    eng = _eng()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # píxeles sin ninguna observación → NaN
        mediana = np.nanmedian(pila, axis=0)
    obs = np.stack([_valido(capa) for capa in pila]).sum(axis=0)
    con_dato = float((obs > 0).mean() * 100)
    mejor_sola = max(float(_valido(c.data).mean() * 100) for _, c in capas)
    if producto == "true_color":
        rango, colormap, st = (0.0, 0.3), "rgb", None
    else:
        _, ficha = expresion_de(producto)
        st = eng.array_stats(mediana) if np.isfinite(mediana).any() else None
        rango, colormap = ficha.get("rango", (-1.0, 1.0)), ficha.get("colormap", "rdylgn")
    ident = lienzo.guardar(mediana, ref.transform, ref.crs)
    plano = eng.BandWindow(mediana if mediana.ndim == 2 else mediana[0], ref.transform, ref.crs, bbox)
    return {
        "producto": producto, "periodo": {"desde": periodo[0].isoformat(), "hasta": periodo[1].isoformat()},
        "metodo": "mediana por píxel de las escenas con la nube enmascarada",
        "escenas": [{"id": s.id, "fecha": str(s.datetime)[:10], "nubes_pct": round(s.cloud_pct, 1)} for s, _ in capas],
        "escenas_fallidas": fallidas or None,
        "cobertura": {"aoi_con_dato_pct": round(con_dato, 1), "mejor_escena_sola_pct": round(mejor_sola, 1),
                      "observaciones_por_pixel": {"media": round(float(obs.mean()), 1), "min": int(obs.min()),
                                                  "max": int(obs.max())}},
        "stats": st,
        "raster": {"url_template": lienzo.url_teselas(ident, rango, colormap), "rescale": list(rango),
                   "colormap": colormap, "bounds": eng._window_bounds4326(plano, bbox)},
    }
