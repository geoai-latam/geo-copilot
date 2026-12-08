"""Tools de embeddings AlphaEarth: parecido, cambio y clasificación (ver embeddings_ops.py)."""

from __future__ import annotations

from typing import Any

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp import embeddings_ops as ops

_AREAS = ["Polygon", "MultiPolygon"]


def resultado(r: dict, titulo: str, tabla: str, columnas: list[str], leyenda: dict | None = None) -> dict:
    if r.get("error"):
        return r
    ras = r["raster"]
    capa = raster_tiles(titulo, ras["url_template"], bounds=ras.get("bounds"), legend=leyenda or {
        "type": "ramp", "field": titulo, "min": ras["rescale"][0], "max": ras["rescale"][1]})
    filas = r.get("ha_por_umbral") or r.get("clases") or []
    return geo_result([capa, table(columnas, filas, name=tabla)], facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, limits) -> None:
    meta = {"annotations": ToolAnnotations(readOnlyHint=True, openWorldHint=True), "structured_output": True}

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"], "example_geojson": ["geometry"]},
                            geometry_types={"aoi_geojson": _AREAS}, outputs=["raster_tiles", "table"], cost="high"), **meta)
    def imagery_embeddings_similar(aoi_geojson: dict, example_geojson: dict, year: int = 2024) -> dict[str, Any]:
        """BUSCAR LUGARES PARECIDOS A UN EJEMPLO dentro de una zona, con los embeddings anuales de AlphaEarth
        (Google DeepMind, 10 m, 2017–2025; resumen de un año de óptico + radar): se marca un polígono o
        punto de ejemplo (una mina, un cultivo de palma, un humedal, un barrio informal) y devuelve la
        similitud de cada píxel con él (capa), las hectáreas por encima de 0,7/0,8/0,85/0,9/0,95 y la
        similitud del ejemplo consigo mismo para orientar el umbral. Cita obligatoria de Google en el
        resultado."""
        r = wrap(ops.run_similar, aoi_geojson, example_geojson, limits, year=int(year))
        return resultado(r, "Similitud con el ejemplo", "Hectáreas por umbral de similitud", ["umbral", "ha", "pct"])

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]}, geometry_types={"aoi_geojson": _AREAS},
                            outputs=["raster_tiles", "table"], cost="high"), **meta)
    def imagery_embeddings_change(aoi_geojson: dict, year_a: int = 2020, year_b: int = 2024) -> dict[str, Any]:
        """CAMBIO ENTRE DOS AÑOS sin depender de nubes ni de la estación: 1 − similitud del embedding
        AlphaEarth del mismo píxel en `year_a` y `year_b` (2017–2025). Devuelve la capa de cambio, las
        hectáreas con cambio > 0,1/0,2/0,3/0,5 y percentiles. Detecta cambios de uso/cobertura
        (deforestación, minería, urbanización, cultivos nuevos) pero no dice cuál: para eso mirar la zona
        con imagery_preview o medir con imagery_change."""
        r = wrap(ops.run_change, aoi_geojson, limits, year_a=int(year_a), year_b=int(year_b))
        return resultado(r, f"Cambio de embedding {year_a}→{year_b}", "Hectáreas por umbral de cambio",
                         ["umbral", "ha", "pct"])

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"], "samples_geojson": ["layer_ref", "geometry"]},
                            geometry_types={"aoi_geojson": _AREAS}, outputs=["raster_tiles", "table"], cost="high"), **meta)
    def imagery_embeddings_classify(aoi_geojson: dict, samples_geojson: dict, year: int = 2024,
                                    label_field: str = "clase", k: int = 5) -> dict[str, Any]:
        """CLASIFICAR UNA ZONA CON POCOS PUNTOS ETIQUETADOS (de 2 a 10 clases, p. ej. bosque / pasto / cultivo
        / agua, unos 5–20 puntos por clase en una FeatureCollection con la propiedad `label_field`): k vecinos
        sobre los embeddings AlphaEarth del año. Devuelve el mapa de clases, hectáreas y % por clase y la
        exactitud de validación cruzada (dejar-uno-fuera) de los puntos dados."""
        r = wrap(ops.run_classify, aoi_geojson, samples_geojson, limits, year=int(year), label_field=label_field, k=int(k))
        leyenda = {"type": "categories", "field": label_field,
                   "items": [{"label": c["clase"], "index": c["color_indice"]} for c in r.get("clases", [])]}
        return resultado(r, "Clasificación por embeddings", "Hectáreas por clase",
                         ["clase", "muestras", "ha", "pct"], leyenda)
