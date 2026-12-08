"""VISTA PREVIA para que un modelo multimodal MIRE la imagen: un PNG pequeño (≤ 1024 px de lado) del AOI
en color o como índice, con estiramiento p2–p98 (el que haría un analista para verla bien), devuelto
como contenido de imagen del MCP junto con los hechos de la escena.

Mirar sirve para lo que las cifras no dicen: si la «pérdida» es una nube mal enmascarada, si hay
una mina, un río desbordado, un trazado nuevo. El modelo describe; las cifras siguen saliendo de las
tools de medición. La nube enmascarada se pinta transparente (gris en el PNG) para que no se confunda
con suelo desnudo.
"""

from __future__ import annotations

import base64
from dataclasses import replace
from typing import Any

import numpy as np

from imagery_mcp.lectura import cloud_mask_payload, elegir_escena, leer_bandas
from imagery_mcp.tiles_render import _COMPOSITES

MAX_LADO = 1024
_GRIS = 96   # lo enmascarado (nube, nodata) en el PNG: gris neutro, no negro ni blanco


def _eng():
    from imagery_mcp import engine

    return engine


def estirar(valores: np.ndarray, valido: np.ndarray) -> tuple[np.ndarray, list[float]]:
    """0–255 con el estiramiento p2–p98 de los píxeles válidos (devuelve también el rango usado)."""
    v = valores[valido]
    lo, hi = (float(np.percentile(v, 2)), float(np.percentile(v, 98))) if v.size else (0.0, 1.0)
    escala = np.clip((np.nan_to_num(valores) - lo) / max(1e-9, hi - lo), 0, 1)
    return (escala * 255).astype("uint8"), [round(lo, 4), round(hi, 4)]


def _color(bandas: dict[str, np.ndarray], nombres: tuple[str, ...], valido: np.ndarray) -> tuple[np.ndarray, list]:
    canales, rangos = zip(*(estirar(bandas[n], valido) for n in nombres), strict=True)
    return np.stack(canales), list(rangos)


def _indice(producto: str, bandas: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray, dict]:
    from rio_tiler.colormap import cmap

    from imagery_mcp import bandmath
    from imagery_mcp.series import expresion_de

    expr, ficha = expresion_de(producto)
    arbol, _ = bandmath.analizar(expr, set(bandas))
    datos = bandmath.evaluar(arbol, bandas)
    bandmath.fuera_de_dominio(datos, ficha.get("dominio"))
    lo, hi = ficha.get("rango", (-1.0, 1.0))
    gris = (np.clip((np.nan_to_num(datos) - lo) / max(1e-9, hi - lo), 0, 1) * 255).astype("uint8")
    paleta = cmap.get(ficha.get("colormap", "rdylgn"))
    tabla = np.array([paleta[i][:3] for i in range(256)], "uint8")
    rgb = np.moveaxis(tabla[gris], -1, 0)
    return rgb, np.isfinite(datos), {"formula": expr, "rango": [lo, hi], "colormap": ficha.get("colormap"),
                                     "lectura": ficha.get("lectura")}


def _png(rgb: np.ndarray, valido: np.ndarray) -> bytes:
    from rio_tiler.models import ImageData

    rgb = np.where(valido[None], rgb, _GRIS).astype("uint8")
    return ImageData(rgb).render(img_format="PNG", add_mask=False)


def _bandas_de(producto: str) -> list[str]:
    if producto in _COMPOSITES:
        return list(_COMPOSITES[producto])
    from imagery_mcp import bandmath
    from imagery_mcp.series import expresion_de
    from imagery_mcp.tools_bandmath import UNIVERSO

    return bandmath.analizar(expresion_de(producto)[0], set(UNIVERSO))[1]


CANDIDATAS = 6   # escenas que se prueban en miniatura
NUBES_CANDIDATAS = 80.0   # sin tope pedido: la nube de la escena ENTERA es mal filtro previo (Chocó: 1 candidata a ≤20 %)
LADO_SONDEO = 96


def _fraccion_valida(provider: Any, escena: Any, nombres: list[str], bbox: Any, limits: Any) -> float:
    try:
        b = leer_bandas(provider, escena, nombres, bbox, limits, max_lado_px=LADO_SONDEO)
    except _eng().ImageryError:
        return -1.0
    return float(np.all([np.isfinite(b.valores[n]) for n in nombres], axis=0).mean())


def mejor_escena_local(provider: Any, el: Any, nombres: list[str], limits: Any) -> tuple[Any, list[dict]]:
    """Entre las escenas menos nubladas, la que deja MÁS área válida DENTRO del AOI. La nubosidad de la escena
    entera engaña: en el Chocó una escena «13 % nubes» tapaba el área completa."""
    from concurrent.futures import ThreadPoolExecutor

    ordenadas = sorted(el.scenes, key=lambda s: getattr(s, "cloud_pct", None) or 0.0)[:CANDIDATAS]
    if el.scene not in ordenadas:
        ordenadas = [el.scene, *ordenadas[: CANDIDATAS - 1]]
    with ThreadPoolExecutor(max_workers=len(ordenadas)) as pool:
        fr = list(pool.map(lambda s: _fraccion_valida(provider, s, nombres, el.bbox, limits), ordenadas))
    sondeo = [{"id": s.id, "valido_en_aoi_pct": round(100 * f, 1) if f >= 0 else None} for s, f in zip(ordenadas, fr, strict=True)]
    mejor = max(range(len(ordenadas)), key=lambda i: fr[i])
    return ordenadas[mejor], sondeo


def cuadro_si_es_punto(aoi: dict, radio_m: float) -> dict:
    """Un punto (o puntos) → el cuadro de `radio_m` alrededor: «mira 1 km alrededor de -76.528, 1.030» no
    necesitaba que el agente fabricara un polígono (el mini terminaba pidiendo marcar el mapa)."""
    import math

    from imagery_mcp.aoi import geometrias

    geoms = geometrias(aoi)
    if not geoms or any(g.get("type") not in ("Point", "MultiPoint") for g in geoms):
        return aoi
    pts = [p for g in geoms for p in ([g["coordinates"]] if g["type"] == "Point" else g["coordinates"])]
    r = max(50.0, min(float(radio_m), 25_000.0))
    lat = sum(p[1] for p in pts) / len(pts)
    dy, dx = r / 110_574.0, r / (111_320.0 * max(0.01, math.cos(math.radians(lat))))
    x0, x1 = min(p[0] for p in pts) - dx, max(p[0] for p in pts) + dx
    y0, y1 = min(p[1] for p in pts) - dy, max(p[1] for p in pts) + dy
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def run_preview(provider: Any, aoi_geojson: dict, limits: Any, *, product: str = "true_color",
                date_from: str | None = None, date_to: str | None = None, scene_id: str | None = None,
                max_cloud_pct: float | None = None, collection: str | None = None, max_px: int = 512,
                radius_m: float = 500.0) -> dict:
    eng = _eng()
    aoi_geojson = cuadro_si_es_punto(aoi_geojson, radius_m)
    lado = max(64, min(int(max_px), MAX_LADO))
    nombres = _bandas_de(product)
    nubes = max_cloud_pct if (max_cloud_pct is not None or scene_id) else NUBES_CANDIDATAS
    el = elegir_escena(provider, aoi_geojson, date_from, date_to, scene_id, limits, nubes, collection)
    sondeo: list[dict] = []
    if not scene_id and len(el.scenes) > 1:
        escena, sondeo = mejor_escena_local(provider, el, nombres, limits)
        el = replace(el, scene=escena)
    leidas = leer_bandas(provider, el.scene, nombres, el.bbox, limits, max_lado_px=lado)
    valido = np.all([np.isfinite(leidas.valores[n]) for n in nombres], axis=0)
    if product in _COMPOSITES:
        rgb, rangos = _color(leidas.valores, tuple(nombres), valido)
        pintura: dict[str, Any] = {"bandas_rgb": nombres, "estiramiento_p2_p98": rangos}
    else:
        rgb, valido_i, pintura = _indice(product, leidas.valores)
        valido &= valido_i
    if not valido.any():
        raise eng.ImageryError("la vista quedó vacía: todo el AOI está bajo nube o sin dato en esa escena")
    png = _png(rgb, valido)
    plano = eng.BandWindow(leidas.valores[nombres[0]], leidas.transform, leidas.crs, el.bbox)
    return {
        "png_b64": base64.b64encode(png).decode(),
        "producto": product, "pintura": pintura,
        "escena": eng.scene_payload(el.scene, el.bbox, el.contained),
        "pixeles": {"alto": int(rgb.shape[1]), "ancho": int(rgb.shape[2]),
                    "metros_por_pixel": round(abs(leidas.transform.a), 1)},
        "cloud_mask": cloud_mask_payload(leidas.cloud_pct_masked),
        "pct_px_sin_dato": round(100.0 * float((~valido).mean()), 1),
        "gris_es": "nube enmascarada o sin dato (no es suelo)",
        "escenas_probadas": sondeo or None,
        "bounds": eng._window_bounds4326(plano, el.bbox),
    }
