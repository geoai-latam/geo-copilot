"""LECTURA genérica para las operaciones nuevas (fórmula libre, series, compuestos, quemas): elegir
la escena de un AOI y leer N bandas de ella alineadas a una grilla, en reflectancia y con la máscara
de nubes aplicada. Es el mismo camino que el NDVI (`engine._ndvi_window`), sin atarse a dos bandas.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from imagery_mcp.aoi import aoi_bbox, bbox_polygon, check_aoi, rango_fechas

#: Bandas que no son reflectancia (capas de calidad o la vista en color): no entran en fórmulas.
NO_REFLECTANCIA = frozenset({"visual", "scl", "cloud", "snow", "aot", "wvp"})
#: Más bandas = más lecturas remotas por escena; una fórmula razonable usa pocas.
MAX_BANDAS = 6


def _eng():
    from imagery_mcp import engine

    return engine


@dataclass
class Eleccion:
    """La escena elegida para un AOI y lo que hace falta para declararla."""

    scene: Any
    contained: bool
    scenes: list
    bbox: tuple
    d0: str
    d1: str


@dataclass
class Bandas:
    """Las bandas leídas en una grilla común (la de la primera) y cuánto tapó la nube."""

    valores: dict[str, np.ndarray]
    transform: Any
    crs: Any
    cloud_pct_masked: float | None


def bandas_de(scene: Any) -> set[str]:
    """Las bandas de reflectancia que trae la escena (nombres canónicos)."""
    return {b for b in (getattr(scene, "bands", None) or {}) if b not in NO_REFLECTANCIA}


def elegir_escena(provider: Any, aoi_geojson: dict, date_from: str | None, date_to: str | None,
                  scene_id: str | None, limits: Any, max_cloud_pct: float | None = None,
                  collection: str | None = None) -> Eleccion:
    """La escena menos nublada que contiene el AOI (o la de mejor cobertura), como el NDVI."""
    from imagery_mcp.operaciones import _con_coleccion, _que_se_busco

    eng = _eng()
    bbox = aoi_bbox(aoi_geojson)
    check_aoi(bbox, limits)
    d0, d1 = rango_fechas(date_from, date_to, limits)
    scenes = provider.search(bbox_polygon(bbox), d0, d1, eng._effective_cloud(max_cloud_pct, limits), 10,
                             **_con_coleccion(collection))
    if scene_id:
        scenes = eng._filter_requested_scene(provider, scenes, scene_id, collection)
    scene, contained = eng.select_scene(scenes, bbox,
                                        busqueda=_que_se_busco(collection, d0, d1, max_cloud_pct, limits))
    return Eleccion(scene, contained, scenes, bbox, d0, d1)


def _resigner(provider: Any, href: str):
    def _f():
        inv = getattr(provider, "invalidate_token", None)
        if inv:
            inv()
        return provider.sign(href)
    return _f


def _hrefs(scene: Any, nombres: list[str]) -> dict[str, str]:
    eng = _eng()
    hrefs = {n: eng._href_banda(scene, n) for n in nombres}
    faltan = [n for n, h in hrefs.items() if not h]
    if faltan:
        raise eng.ImageryError(f"la escena {scene.id} no trae la(s) banda(s) {faltan}; "
                               f"trae: {sorted(bandas_de(scene))}")
    return hrefs  # type: ignore[return-value]


def leer_bandas(provider: Any, scene: Any, nombres: list[str], bbox: Any, limits: Any,
                max_lado_px: int | None = None) -> Bandas:
    """Lee las bandas en paralelo, las lleva a la grilla de la primera y pone NaN donde hay nube
    o nodata (un 0 en cualquier banda es el nodata del recorte)."""
    from concurrent.futures import ThreadPoolExecutor

    from imagery_mcp.radiometria import check_unidades_coherentes, scene_scaling

    eng = _eng()
    if not nombres or len(nombres) > MAX_BANDAS:
        raise eng.ImageryError(f"una operación usa entre 1 y {MAX_BANDAS} bandas (pediste {len(nombres)})")
    hrefs = _hrefs(scene, nombres)
    for otra in nombres[1:]:   # todas en la misma unidad que la primera, antes de leer nada
        check_unidades_coherentes(scene, (nombres[0], otra))
    with ThreadPoolExecutor(max_workers=3) as pool:
        futuros = {n: pool.submit(eng.read_band_window, provider.sign(h), bbox,
                                  retries=limits.band_read_retries, resign=_resigner(provider, h),
                                  scaling=scene_scaling(scene, n), max_lado_px=max_lado_px)
                   for n, h in hrefs.items()}
        ventanas = {n: f.result() for n, f in futuros.items()}
    ref = ventanas[nombres[0]]
    alineadas = {n: (w if w.data.shape == ref.data.shape else eng.reproject_like(w, ref)).data
                 for n, w in ventanas.items()}
    alto = min(a.shape[0] for a in alineadas.values())
    ancho = min(a.shape[1] for a in alineadas.values())
    valores = {n: a[:alto, :ancho].astype("float32") for n, a in alineadas.items()}
    sin_dato = np.zeros((alto, ancho), dtype=bool)
    for a in valores.values():
        sin_dato |= ~np.isfinite(a) | (a == 0)
    nube_pct = _aplicar_nubes(provider, scene, bbox, ref, (alto, ancho), sin_dato)
    for a in valores.values():
        a[sin_dato] = np.nan
    return Bandas(valores, ref.transform, ref.crs, nube_pct)


def _aplicar_nubes(provider: Any, scene: Any, bbox: Any, ref: Any, forma: tuple[int, int],
                   sin_dato: np.ndarray) -> float | None:
    """Marca la nube en `sin_dato` (in situ) y devuelve el % de píxeles que tapó; None sin máscara."""
    if not getattr(scene, "scl_href", None):
        return None
    mascara = _eng().read_scl_mask(provider.sign(scene.scl_href), bbox, forma,
                                   ref_transform=ref.transform, ref_crs=ref.crs,
                                   kind=getattr(scene, "mask_kind", "scl"))
    if mascara is None:
        return None
    mascara = mascara[: forma[0], : forma[1]]
    sin_dato |= mascara
    return round(100.0 * int(mascara.sum()) / max(1, mascara.size), 1)


def cloud_mask_payload(cloud_pct: float | None) -> dict:
    if cloud_pct is None:
        return {"applied": False, "nota": "máscara de nubes no disponible; las estadísticas incluyen nubes"}
    return {"applied": True, "pct_px_enmascarados": cloud_pct}
