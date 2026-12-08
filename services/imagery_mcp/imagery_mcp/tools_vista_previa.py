"""Tool `imagery_preview`: un PNG del AOI que un modelo multimodal puede mirar (ver vista_previa.py)."""

from __future__ import annotations

import json
from typing import Literal

from geo_mcp_kit import geo_meta, geo_result
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

from imagery_mcp.vista_previa import run_preview


def resultado(r: dict) -> CallToolResult:
    if r.get("error"):
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(r, ensure_ascii=False))],
                              structuredContent=r)
    png = r.pop("png_b64")
    hechos = geo_result([], facts=r)
    return CallToolResult(content=[ImageContent(type="image", data=png, mimeType="image/png"),
                                   TextContent(type="text", text=json.dumps(r, ensure_ascii=False, default=str))],
                          structuredContent=hechos)


def registrar(mcp, wrap, provider, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]}, outputs=[], cost="medium"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def imagery_preview(
        aoi_geojson: dict,
        product: Literal["true_color", "false_color", "agriculture", "swir", "ndvi", "ndwi", "ndbi", "ndmi",
                         "nbr", "mndwi", "evi", "savi", "bsi"] = "true_color",
        date_from: str | None = None,
        date_to: str | None = None,
        scene_id: str | None = None,
        max_cloud_pct: float | None = None,
        collection: Literal["sentinel-2-l2a", "landsat-c2-l2"] = "sentinel-2-l2a",
        max_px: int = 512,
        radius_m: float = 500.0,
    ) -> CallToolResult:
        """VER LA IMAGEN: devuelve un PNG del AOI (≤ 1024 px; por defecto 512) para que un modelo con visión
        lo MIRE y describa lo que hay (una mina, un río desbordado, una vía nueva, si una «pérdida» es en
        realidad una nube), en color real, falso color (vegetación en rojo), agricultura, SWIR o un índice.
        Estiramiento p2–p98; lo GRIS es nube o sin dato, no suelo. Incluye la escena, la resolución y el %
        enmascarado. Basta un PUNTO (lon, lat): se mira el cuadro de `radius_m` alrededor (por defecto 500 m →
        1 km de lado). Mirar no es medir: las cifras salen de imagery_ndvi / imagery_change / etc."""
        return resultado(wrap(run_preview, provider, aoi_geojson, limits, product=product, date_from=date_from,
                              date_to=date_to, scene_id=scene_id, max_cloud_pct=max_cloud_pct,
                              collection=collection, max_px=int(max_px), radius_m=float(radius_m)))
