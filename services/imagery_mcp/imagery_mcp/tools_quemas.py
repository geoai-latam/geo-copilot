"""Tool `imagery_burn_severity`: severidad de quema por dNBR (ver quemas.py)."""

from __future__ import annotations

from typing import Any, Literal

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp.quemas import run_burn_severity

_COLUMNAS = ["clase", "dnbr_desde", "dnbr_hasta", "ha", "pct"]


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    ras = r["raster"]
    titulo = f"Severidad de quema (dNBR) {r['escena_antes']['fecha']}→{r['escena_despues']['fecha']}"
    capa = raster_tiles(titulo, ras["url_template"], bounds=ras.get("bounds"),
                        legend={"type": "ramp", "field": "dNBR", "min": ras["rescale"][0], "max": ras["rescale"][1],
                                "nota": f"≥ {r['umbral_quemado_dnbr']} quemado; ≥ 0,66 severidad alta"})
    return geo_result([capa, table(_COLUMNAS, r["clases"], name="Hectáreas por clase de severidad")],
                      facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, provider, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon"]},
                            outputs=["raster_tiles", "table"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_burn_severity(
        aoi_geojson: dict,
        event_date: str | None = None,
        scene_a: str | None = None,
        scene_b: str | None = None,
        max_cloud_pct: float | None = None,
        collection: Literal["sentinel-2-l2a", "landsat-c2-l2"] = "sentinel-2-l2a",
    ) -> dict[str, Any]:
        """SEVERIDAD DE UN INCENDIO por dNBR (NBR antes − NBR después) con las HECTÁREAS por clase de USGS
        (rebrote, sin quemar, baja, moderada-baja, moderada-alta, alta), el total quemado (dNBR ≥ 0,1),
        el RBR y la capa en el mapa. Basta la fecha del incendio (`event_date`): elige solo el mejor par
        de escenas (90 días antes, 60 después); o se pasan `scene_a`/`scene_b` de imagery_find_pairs. Un
        dNBR alto también puede ser cosecha o deslizamiento: el resultado lo advierte."""
        return resultado(wrap(run_burn_severity, provider, aoi_geojson, limits, event_date=event_date,
                              scene_a=scene_a, scene_b=scene_b, collection=collection, max_cloud_pct=max_cloud_pct))
