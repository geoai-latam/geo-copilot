"""Tool `imagery_flood_sar`: inundación por radar Sentinel-1 antes/después (ver inundacion.py)."""

from __future__ import annotations

from typing import Any

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp import lienzo
from imagery_mcp.inundacion import run_flood


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    ras = r["raster"]
    titulo = f"Inundación (radar) {r['escena_antes']['fecha']}→{r['escena_despues']['fecha']}"
    leyenda = lienzo.leyenda_categorias("agua", [
        {"label": "inundación nueva", "index": 3}, {"label": "agua permanente", "index": 0},
        {"label": "agua que se retiró", "index": 2}])
    filas = [{"categoria": k.replace("_", " "), "ha": v} for k, v in r["ha"].items()]
    return geo_result([raster_tiles(titulo, ras["url_template"], bounds=ras.get("bounds"), legend=leyenda),
                       table(["categoria", "ha"], filas, name="Hectáreas de agua")],
                      facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon"]},
                            outputs=["raster_tiles", "table"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_flood_sar(aoi_geojson: dict, event_date: str, days_before: int = 30, days_after: int = 15,
                          water_threshold_db: float | None = None) -> dict[str, Any]:
        """¿QUÉ SE INUNDÓ? Con radar Sentinel-1 (ve a través de las nubes y de noche): par de la misma órbita
        antes y después de `event_date`, agua por umbral en VV (Otsu, o `water_threshold_db`) y caída > 3 dB,
        laderas > 5° y terreno a más de 15 m sobre su cauce (HAND) descartados con el DEM. Devuelve las HECTÁREAS de inundación nueva, agua permanente y
        agua que se retiró, el umbral usado y una capa (rojo = inundación nueva, azul = permanente, verde =
        se retiró). No ve agua bajo bosque cerrado ni entre edificios."""
        return resultado(wrap(run_flood, aoi_geojson, limits, event_date=event_date, days_before=int(days_before),
                              days_after=int(days_after), water_threshold_db=water_threshold_db))
