"""Tool `imagery_cloudfree_composite`: mediana sin nubes de varias escenas (ver compuesto.py)."""

from __future__ import annotations

from typing import Any, Literal

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, stats
from mcp.types import ToolAnnotations

from imagery_mcp.compuesto import run_cloudfree_composite


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    ras, cob = r["raster"], r.get("cobertura") or {}
    periodo = r.get("periodo") or {}
    nombre = f"Compuesto {r['producto']} {periodo.get('desde', '')}→{periodo.get('hasta', '')}"
    leyenda = None if ras["colormap"] == "rgb" else {"type": "ramp", "field": r["producto"].upper(),
                                                       "min": ras["rescale"][0], "max": ras["rescale"][1]}
    items = [{"label": "AOI con dato", "value": cob.get("aoi_con_dato_pct"), "unit": "%"},
             {"label": "mejor escena sola", "value": cob.get("mejor_escena_sola_pct"), "unit": "%"},
             {"label": "escenas", "value": len(r.get("escenas") or [])}]
    items += [{"label": k, "value": v} for k, v in (r.get("stats") or {}).items() if k in ("mean", "p2", "p50", "p98")]
    return geo_result([raster_tiles(nombre, ras["url_template"], bounds=ras.get("bounds"), legend=leyenda),
                       stats(items, name=nombre)], facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, provider, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon", "Point"]},
                            outputs=["raster_tiles", "stats"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_cloudfree_composite(
        aoi_geojson: dict,
        product: Literal["true_color", "ndvi", "ndwi", "ndbi", "ndmi", "nbr", "mndwi", "evi", "savi", "bsi"] = "true_color",
        date_from: str | None = None,
        date_to: str | None = None,
        max_cloud_pct: float = 80.0,
        max_scenes: int = 8,
        collection: Literal["sentinel-2-l2a", "landsat-c2-l2"] = "sentinel-2-l2a",
    ) -> dict[str, Any]:
        """IMAGEN SIN NUBES de una zona: la mediana por píxel de varias escenas (hasta 12; por defecto 8
        de los últimos 90 días) con la nube enmascarada, en color real o como índice (NDVI, EVI…). Para
        zonas casi siempre nubladas (Andes, Pacífico, Amazonía) donde ninguna escena sola sirve. Dice qué
        escenas entraron, qué % del AOI quedó con dato frente a la mejor escena sola y cuántas
        observaciones tuvo cada píxel. Periodo de hasta 1 año; no mezcla antes y después de un cambio
        (para eso imagery_find_pairs + imagery_change)."""
        return resultado(wrap(run_cloudfree_composite, provider, aoi_geojson, limits, product=product,
                              date_from=date_from, date_to=date_to, max_cloud_pct=float(max_cloud_pct),
                              collection=collection, max_scenes=int(max_scenes)))
