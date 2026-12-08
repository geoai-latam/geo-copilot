"""Tool `imagery_urban_growth`: superficie construida 1975–2030 con GHS-BUILT-S del JRC (ver urbano.py)."""

from __future__ import annotations

from typing import Any

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp.urbano import run_urban_growth


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    from imagery_mcp.vista import _colores

    ras, c = r["raster"], r["cambio"]
    leyenda = {"type": "ramp", "field": f"m² construidos nuevos por celda {c['desde']}–{c['hasta']}",
               "min": 0, "max": 4000, "colores": _colores(ras["colormap"])}
    return geo_result([raster_tiles(f"Crecimiento construido {c['desde']}–{c['hasta']}", ras["url_template"],
                                    bounds=ras.get("bounds"), legend=leyenda),
                       table(["anio", "construido_ha", "pct_del_area", "tipo"], r["serie"],
                             name="Superficie construida por época")],
                      facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon"]},
                            outputs=["raster_tiles", "table"], cost="medium"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_urban_growth(aoi_geojson: dict, year_a: int = 2000, year_b: int = 2020) -> dict[str, Any]:
        """CRECIMIENTO URBANO / SUPERFICIE CONSTRUIDA de un municipio, barrio o zona entre dos años, con
        GHS-BUILT-S R2023A del JRC (m² construidos por celda de ~90 m, épocas cada 5 años 1975–2030; 2025 y
        2030 son proyecciones del modelo y se marcan). Devuelve la serie completa (ha y % del área por
        época), el cambio entre `year_a` y `year_b` (ha, %, tasa anual compuesta) y un mapa de dónde creció.
        Mide techos, no predios ni licencias: para eso, los datos catastrales o DANE."""
        return resultado(wrap(run_urban_growth, aoi_geojson, limits, year_a=int(year_a), year_b=int(year_b)))
