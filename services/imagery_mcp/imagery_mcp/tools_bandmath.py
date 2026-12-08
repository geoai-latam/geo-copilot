"""Tool `imagery_band_math`: un índice por fórmula (EVI, SAVI, BSI o la que pida el agente) sobre la
escena menos nublada de un AOI. Devuelve las estadísticas y la capa (teselas del lienzo de
resultados). Va aparte de `server.py` (no pasa de 500 líneas): `registrar` la monta en el FastMCP.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
from geo_mcp_kit import geo_meta, geo_result, raster_tiles, stats
from mcp.types import ToolAnnotations

from imagery_mcp import bandmath, lienzo
from imagery_mcp.aoi import recortar_al_aoi
from imagery_mcp.lectura import bandas_de, cloud_mask_payload, elegir_escena, leer_bandas

#: Todas las bandas de reflectancia que puede traer alguna colección (para validar antes de buscar).
UNIVERSO = {"coastal", "blue", "green", "red", "rededge1", "rededge2", "rededge3", "nir", "nir08", "nir09",
            "swir16", "swir22"}


def _eng():
    from imagery_mcp import engine

    return engine


def _formula(expression: str | None, recipe: str | None) -> tuple[str, dict[str, Any] | None]:
    if recipe:
        receta = bandmath.RECETAS.get(recipe.lower())
        if receta is None:
            raise _eng().ImageryError(f"receta desconocida: {recipe!r}; válidas: {', '.join(bandmath.RECETAS)}")
        return receta["expr"], receta
    if not expression:
        raise _eng().ImageryError("pide una `recipe` (evi, savi, bsi) o escribe la `expression`")
    return expression, None


def _rampa(datos: np.ndarray, st: dict, receta: dict | None, rescale: list[float] | None) -> tuple:
    if rescale and len(rescale) == 2 and rescale[0] < rescale[1]:
        return (float(rescale[0]), float(rescale[1])), (receta or {}).get("colormap", "viridis")
    if receta:
        return receta["rango"], receta["colormap"]
    lo, hi = st["p2"], st["p98"]
    return ((lo, hi) if hi - lo > 1e-6 else (lo - 1.0, hi + 1.0)), "viridis"


def run_band_math(provider: Any, aoi_geojson: dict, limits: Any, *, expression: str | None = None,
                  recipe: str | None = None, date_from: str | None = None, date_to: str | None = None,
                  scene_id: str | None = None, max_cloud_pct: float | None = None,
                  collection: str | None = None, rescale: list[float] | None = None) -> dict:
    eng = _eng()
    expr, receta = _formula(expression, recipe)
    try:
        arbol, usadas = bandmath.analizar(expr, UNIVERSO)
    except bandmath.FormulaInvalida as exc:
        raise eng.ImageryError(str(exc)) from None
    el = elegir_escena(provider, aoi_geojson, date_from, date_to, scene_id, limits, max_cloud_pct, collection)
    faltan = [b for b in usadas if b not in bandas_de(el.scene)]
    if faltan:
        raise eng.ImageryError(f"la colección no trae {faltan}; bandas de esta escena: {sorted(bandas_de(el.scene))}")
    leidas = leer_bandas(provider, el.scene, usadas, el.bbox, limits)
    try:
        datos = recortar_al_aoi(bandmath.evaluar(arbol, leidas.valores), aoi_geojson, leidas.transform, leidas.crs)
    except bandmath.FormulaInvalida as exc:
        raise eng.ImageryError(str(exc)) from None
    descartados = bandmath.fuera_de_dominio(datos, (receta or {}).get("dominio"))
    if not np.isfinite(datos).any():
        raise eng.ImageryError("la fórmula no dio ningún valor válido en el AOI (¿todo nube o nodata, "
                               "o una división por cero en toda la zona?)")
    st = eng.array_stats(datos)
    rango, colormap = _rampa(datos, st, receta, rescale)
    ident = lienzo.guardar(datos, leidas.transform, leidas.crs)
    from imagery_mcp.operaciones import _hecho_coleccion

    return {
        "index": {"id": recipe or "formula", "nombre": (receta or {}).get("nombre", "Fórmula"),
                  "formula": expr, "bandas": usadas, "lectura": (receta or {}).get("lectura")},
        "collection": _hecho_coleccion(el.scene) or None,
        "scene": eng.scene_payload(el.scene, el.bbox, el.contained),
        "alternatives": eng.alternatives_payload(el.scenes, el.scene, el.bbox),
        "stats": st, "cloud_mask": cloud_mask_payload(leidas.cloud_pct_masked),
        "descartes": {"px_fuera_de_dominio": descartados, "dominio": list(receta["dominio"]),
                      "por_que": "valores imposibles para el índice (denominador ~0 en bordes de nube, agua "
                                 "o sombra); quedan sin valor"} if descartados else None,
        "raster": {"url_template": lienzo.url_teselas(ident, rango, colormap), "rescale": list(rango),
                   "colormap": colormap, "bounds": eng._window_bounds4326(_Ventana(datos, leidas), el.bbox)},
        "degraded": None if el.contained else
        f"ninguna escena contiene el AOI completo; se usó la de mejor cobertura ({el.scene.coverage_pct(el.bbox)}%)",
    }


class _Ventana:
    """Lo mínimo que `_window_bounds4326` necesita para calcular el extent real."""

    def __init__(self, datos: np.ndarray, leidas: Any):
        self.data, self.transform, self.crs = datos, leidas.transform, leidas.crs


def resultado(r: dict) -> dict:
    """Resultado del motor → GeoResult (capa + estadísticas + hechos)."""
    if r.get("error"):
        return r
    from imagery_mcp.georesult import _fecha, _hechos, _items

    ind, ras = r.get("index") or {}, r.get("raster") or {}
    fecha = _fecha(r.get("scene"))
    nombre = f"{ind.get('nombre', 'Fórmula')} {fecha}".strip()
    arts = [raster_tiles(nombre, ras["url_template"], bounds=ras.get("bounds"), datetime=fecha or None,
                         legend={"type": "ramp", "field": ind.get("nombre", "Fórmula"),
                                 "min": ras["rescale"][0], "max": ras["rescale"][1]}),
            stats(_items(r.get("stats")), name=f"Estadísticas {ind.get('nombre', 'Fórmula')}")]
    return geo_result(arts, facts=_hechos(r))


def registrar(mcp, wrap, provider, limits) -> None:
    """Monta la tool sobre `mcp`; `wrap` es la ejecución con tiempo máximo."""

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon", "Point"]},
                            outputs=["raster_tiles", "stats"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_band_math(
        aoi_geojson: dict,
        recipe: Literal["evi", "savi", "bsi"] | None = None,
        expression: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        scene_id: str | None = None,
        max_cloud_pct: float | None = None,
        collection: Literal["sentinel-2-l2a", "landsat-c2-l2"] = "sentinel-2-l2a",
        rescale: list[float] | None = None,
    ) -> dict[str, Any]:
        """Índice por FÓRMULA sobre la escena menos nublada de una zona, en reflectancia y con la nube
        enmascarada. Recetas: `evi` (vegetación densa sin saturar), `savi` (vegetación rala con suelo
        visible), `bsi` (suelo desnudo: tierra removida, minería, vías nuevas). O una `expression` propia
        con las bandas blue, green, red, nir, swir16, swir22 (y en Sentinel-2 también rededge1-3,
        coastal…), números, + - * / **, <, >, abs, sqrt, log, minimum, maximum y where(cond, a, b).
        Ej.: "(nir - swir22) / (nir + swir22)". Para NDVI/NDWI/NDBI/NDMI/NBR/MNDWI usa imagery_ndvi.
        Devuelve la capa (teselas) y estadísticas; `index.formula` dice exactamente qué se calculó."""
        return resultado(wrap(run_band_math, provider, aoi_geojson, limits, expression=expression,
                              recipe=recipe, date_from=date_from, date_to=date_to, scene_id=scene_id,
                              max_cloud_pct=max_cloud_pct, collection=collection, rescale=rescale))
