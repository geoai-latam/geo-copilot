"""Tool `imagery_canopy_height`: altura del dosel con el CHMv2 de Meta/WRI (ver dosel.py)."""

from __future__ import annotations

from typing import Any

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp.dosel import run_canopy_height


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    ras = r["raster"]
    from imagery_mcp.vista import _colores

    leyenda = {"type": "ramp", "field": "altura del dosel (m)", "min": 0, "max": 40, "colores": _colores(ras["colormap"])}
    return geo_result([raster_tiles("Altura del dosel (CHMv2)", ras["url_template"], bounds=ras.get("bounds"),
                                    legend=leyenda),
                       table(["clase_m", "ha"], r["ha_por_clase_de_altura"], name="Hectáreas por altura del dosel")],
                      facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon"]},
                            outputs=["raster_tiles", "table"], cost="medium"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_canopy_height(aoi_geojson: dict, min_height_m: float = 5.0) -> dict[str, Any]:
        """ALTURA DEL DOSEL (árboles y vegetación) en un área, con el CHMv2 de Meta/WRI: un modelo entrenado con
        lidar sobre imágenes de ~1 m (CC BY 4.0). Devuelve altura media y percentiles, hectáreas por clase de
        altura (0–2, 2–5, 5–10, 10–20, 20–30, ≥30 m), hectáreas y % sobre `min_height_m` (5 m = umbral de
        bosque de la FAO), y un mapa. Es una FOTO de un momento (imágenes de fechas variadas, hasta ~2019),
        no un cambio: para pérdida de bosque usa imagery_forest_check. El agua sale como 0 m."""
        return resultado(wrap(run_canopy_height, aoi_geojson, limits, min_height_m=float(min_height_m)))
