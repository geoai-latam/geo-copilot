"""Operaciones sobre los embeddings de AlphaEarth (ver embeddings.py): buscar lugares PARECIDOS a un
ejemplo, medir CAMBIO entre dos años y CLASIFICAR con pocos puntos etiquetados (k vecinos).

Hechos, no juicios: hectáreas por umbral (no un umbral elegido por el código), la similitud del
propio ejemplo, la exactitud de validación cruzada de la clasificación. El agente decide qué es
«parecido» o «cambió» para la pregunta que tiene.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import numpy as np

from imagery_mcp import embeddings as emb_mod
from imagery_mcp import lienzo
from imagery_mcp.aoi import aoi_bbox, check_aoi

UMBRALES_SIMILITUD = (0.7, 0.8, 0.85, 0.9, 0.95)
UMBRALES_CAMBIO = (0.1, 0.2, 0.3, 0.5)
MAX_MUESTRAS = 500
MAX_CLASES = 10


def _eng():
    from imagery_mcp import engine

    return engine


def _mascara(geojson: dict, emb: Any) -> np.ndarray:
    """Píxeles de la rejilla dentro de la geometría (polígono) o el píxel del punto."""
    from rasterio.features import geometry_mask
    from rasterio.warp import transform_geom

    from imagery_mcp.aoi import geometrias

    forma = emb.crudo.shape[1:]
    m = np.zeros(forma, dtype=bool)
    areas = []
    # una FeatureCollection (el límite de lugares-mcp) fallaba: «Unsupported geometry type» (banco, 2026-12-08)
    for g in (transform_geom("EPSG:4326", emb.crs, x) for x in geometrias(geojson)):
        if g["type"] in ("Point", "MultiPoint"):
            puntos = [g["coordinates"]] if g["type"] == "Point" else g["coordinates"]
            for x, y in puntos:
                c, r = ~emb.transform * (x, y)
                if 0 <= int(r) < forma[0] and 0 <= int(c) < forma[1]:
                    m[int(r), int(c)] = True
        else:
            areas.append(g)
    if areas:
        m |= geometry_mask(areas, out_shape=forma, transform=emb.transform, invert=True, all_touched=True)
    return m


def _capa(datos: np.ndarray, emb: Any, rango: tuple[float, float], colormap: str, bbox: Any) -> dict:
    ident = lienzo.guardar(datos, emb.transform, emb.crs, categorica=colormap in lienzo.CATEGORICAS)
    plano = _eng().BandWindow(datos, emb.transform, emb.crs, bbox)
    return {"url_template": lienzo.url_teselas(ident, rango, colormap), "rescale": list(rango),
            "colormap": colormap, "bounds": _eng()._window_bounds4326(plano, bbox)}


def _base(aoi: dict, limits: Any, anio: int) -> tuple[Any, Any]:
    bbox = aoi_bbox(aoi)
    check_aoi(bbox, limits)
    return bbox, emb_mod.leer(bbox, int(anio))


def _ha_por_umbral(valores: np.ndarray, umbrales: tuple, ha: float, mayor: bool) -> list[dict]:
    finitos = valores[np.isfinite(valores)]
    return [{"umbral": u, "ha": round(float(((finitos >= u) if mayor else (finitos <= u)).sum()) * ha, 2),
             "pct": round(100.0 * float(((finitos >= u) if mayor else (finitos <= u)).mean()), 2) if finitos.size else 0.0}
            for u in umbrales]


def run_similar(aoi_geojson: dict, example_geojson: dict, limits: Any, *, year: int = 2024) -> dict:
    eng = _eng()
    bbox, emb = _base(aoi_geojson, limits, year)
    m = _mascara(example_geojson, emb) & emb.valido
    if not m.any():
        raise eng.ImageryError("el ejemplo no cae dentro del AOI (o allí no hay dato): ponlo dentro de la zona")
    filas = np.where(m.any(axis=1))[0]
    sub = emb.vectores(slice(filas.min(), filas.max() + 1))[:, m[filas.min():filas.max() + 1]]
    media = sub.mean(axis=1)
    sim = emb_mod.coseno_con(emb, media)
    del_ejemplo = sim[m]
    return {
        "anio": emb.anio, "metodo": "similitud coseno de cada píxel con el vector medio del ejemplo",
        "ejemplo": {"pixeles": int(m.sum()), "similitud_interna_p10": round(float(np.nanpercentile(del_ejemplo, 10)), 4),
                    "similitud_interna_mediana": round(float(np.nanmedian(del_ejemplo)), 4)},
        "ha_por_umbral": _ha_por_umbral(sim, UMBRALES_SIMILITUD, emb_mod.ha_px(emb), mayor=True),
        "nota": "la similitud interna del ejemplo orienta el umbral: lo que se parece tanto como el ejemplo a sí mismo",
        "ha_px": round(emb_mod.ha_px(emb), 4), "teselas": emb.teselas, **emb_mod.FUENTE,
        "raster": _capa(sim, emb, (0.5, 1.0), "magma", bbox),
    }


def run_change(aoi_geojson: dict, limits: Any, *, year_a: int = 2020, year_b: int = 2024) -> dict:
    eng = _eng()
    if int(year_a) == int(year_b):
        raise eng.ImageryError("pide dos años distintos")
    bbox, a = _base(aoi_geojson, limits, year_a)
    b = emb_mod.leer(bbox, int(year_b))
    if b.crudo.shape != a.crudo.shape or b.transform != a.transform:
        raise eng.ImageryError("los dos años no comparten rejilla en esta zona (cambió la tesela de origen)")
    cambio = 1.0 - emb_mod.coseno_entre(a, b)
    finitos = cambio[np.isfinite(cambio)]
    return {
        "anio_a": a.anio, "anio_b": b.anio, "metodo": "cambio = 1 − similitud coseno del mismo píxel entre los dos años",
        "ha_por_umbral": _ha_por_umbral(cambio, UMBRALES_CAMBIO, emb_mod.ha_px(a), mayor=True),
        "percentiles_cambio": {f"p{p}": round(float(np.percentile(finitos, p)), 4) for p in (50, 90, 99)} if finitos.size else None,
        "nota": "el cambio de embedding incluye cambios de uso, de cobertura y de estado (inundación, quema, cosecha); "
                "para saber QUÉ cambió, mira imagery_preview o imagery_change en esas fechas",
        "ha_px": round(emb_mod.ha_px(a), 4), "teselas": sorted(set(a.teselas + b.teselas)), **emb_mod.FUENTE,
        "raster": _capa(cambio, a, (0.0, 0.6), "ylorrd", bbox),
    }


def _muestras(samples: dict, emb: Any, campo: str) -> tuple[np.ndarray, list[str]]:
    eng = _eng()
    feats = samples.get("features") or []
    if not 2 <= len(feats) <= MAX_MUESTRAS:
        raise eng.ImageryError(f"hacen falta entre 2 y {MAX_MUESTRAS} puntos etiquetados (hay {len(feats)})")
    X, y = [], []
    for f in feats:
        etiqueta = (f.get("properties") or {}).get(campo)
        if etiqueta is None:
            raise eng.ImageryError(f"cada punto necesita la propiedad «{campo}» con su clase")
        m = _mascara(f["geometry"], emb) & emb.valido
        if m.any():
            r, c = np.argwhere(m)[0]
            X.append(emb.vectores(slice(r, r + 1))[:, 0, c])
            y.append(str(etiqueta))
    clases = sorted(set(y))
    if len(clases) < 2 or len(clases) > MAX_CLASES:
        raise eng.ImageryError(f"hacen falta de 2 a {MAX_CLASES} clases con puntos dentro del AOI (hay {len(clases)})")
    return np.array(X, dtype="float32"), y


def _knn(X: np.ndarray, y_idx: np.ndarray, consulta: np.ndarray, k: int) -> np.ndarray:
    sims = consulta @ X.T
    vecinos = np.argsort(-sims, axis=1)[:, :k]
    votos = y_idx[vecinos]
    return np.array([np.bincount(v, minlength=y_idx.max() + 1).argmax() for v in votos])


def run_classify(aoi_geojson: dict, samples_geojson: dict, limits: Any, *, year: int = 2024,
                 label_field: str = "clase", k: int = 5) -> dict:
    bbox, emb = _base(aoi_geojson, limits, year)
    X, y = _muestras(samples_geojson, emb, label_field)
    clases = sorted(set(y))
    y_idx = np.array([clases.index(e) for e in y])
    k = max(1, min(int(k), len(y) - 1))
    loo = [(_knn(np.delete(X, i, 0), np.delete(y_idx, i), X[i:i + 1], k)[0] == y_idx[i]) for i in range(len(y))]
    mapa = np.full(emb.crudo.shape[1:], np.nan, dtype="float32")
    for r in range(0, mapa.shape[0], 64):
        v = emb.vectores(slice(r, r + 64))
        plano = v.reshape(emb_mod.DIMS, -1).T
        mapa[r:r + 64] = _knn(X, y_idx, plano, k).reshape(v.shape[1:])
    mapa[~emb.valido] = np.nan
    ha = emb_mod.ha_px(emb)
    finitos = mapa[np.isfinite(mapa)].astype(int)
    cuenta = Counter(finitos.tolist())
    return {
        "anio": emb.anio, "metodo": f"k vecinos más cercanos (k={k}, similitud coseno) sobre los embeddings",
        "clases": [{"clase": c, "color_indice": i, "muestras": int((y_idx == i).sum()),
                    "ha": round(cuenta.get(i, 0) * ha, 2),
                    "pct": round(100.0 * cuenta.get(i, 0) / max(1, finitos.size), 1)} for i, c in enumerate(clases)],
        "exactitud_validacion_cruzada": round(float(np.mean(loo)), 3),
        "validacion": "dejar-uno-fuera sobre los puntos dados (optimista si los puntos están agrupados)",
        "muestras_fuera_del_aoi": len(samples_geojson.get("features") or []) - len(y),
        "ha_px": round(ha, 4), "teselas": emb.teselas, **emb_mod.FUENTE,
        "raster": _capa(mapa, emb, (0, 255), "tab10", bbox),
    }
