"""Tool `imagery_mining_signals`: indicios de minería a cielo abierto o aluvial (ver mineria.py)."""

from __future__ import annotations

from typing import Any

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp import lienzo
from imagery_mcp.mineria import run_mining_signals


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    ras = r["raster"]
    a, b = r["anios"]
    items = [{"label": f"cambio fuerte {a}–{b} a suelo desnudo o agua FUERA de cauce (indicio de tajo)", "index": 3},
             {"label": "lo mismo DENTRO de un cauce histórico (río o minería aluvial: revisar)", "index": 0},
             {"label": f"cambio fuerte {a}–{b}, otra cobertura", "index": 1}]
    if r.get("parecido_al_ejemplo"):
        items.append({"label": "parecido a la mina de ejemplo", "index": 4})
    return geo_result([raster_tiles(f"Indicios de minería {a}–{b}", ras["url_template"], bounds=ras.get("bounds"),
                                    legend=lienzo.leyenda_categorias("indicio", items)),
                       table(["ha", "lon", "lat", "cambio_medio"], r["parches"], name="Parches con indicio")],
                      facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"], "example_geojson": ["geometry"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon"],
                                            "example_geojson": ["Polygon", "MultiPolygon"]},
                            outputs=["raster_tiles", "table"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_mining_signals(aoi_geojson: dict, year_a: int = 2018, year_b: int = 2024,
                               change_threshold: float = 0.3, example_geojson: dict | None = None,
                               similarity_threshold: float | None = None) -> dict[str, Any]:
        """INDICIOS DE MINERÍA a cielo abierto o aluvial en una zona: píxeles cuyo embedding AlphaEarth cambió
        fuerte entre `year_a` y `year_b` (1 − coseno ≥ `change_threshold`) y que en ESA WorldCover 2021 son
        suelo desnudo o agua; separa lo que cae en un cauce histórico (JRC Global Surface Water), que puede ser el río
        moviendo sus barras o minería aluvial. Opcional: `example_geojson` (polígono de una mina conocida dentro del AOI) para
        marcar lo que se le parece. Devuelve ha, cobertura final del cambio, los parches mayores con
        coordenadas y un mapa. En zonas urbanas o de expansión también marca OBRAS (bodegas, urbanizaciones):
        míralas con imagery_preview. Son INDICIOS, no acusaciones: cruza cada parche con los títulos y solicitudes de
        la ANM y licencias ANLA (Terrnova) antes de concluir nada."""
        return resultado(wrap(run_mining_signals, aoi_geojson, limits, year_a=int(year_a), year_b=int(year_b),
                              change_threshold=float(change_threshold), example_geojson=example_geojson,
                              similarity_threshold=similarity_threshold))
