"""Tool `imagery_time_series`: la serie de un índice sobre un AOI (ver series.py)."""

from __future__ import annotations

from typing import Any, Literal

from geo_mcp_kit import geo_meta, geo_result, stats, table
from mcp.types import ToolAnnotations

from imagery_mcp.series import run_time_series

_COLUMNAS = ["fecha", "media", "p10", "p50", "p90", "validos_pct", "nubes_escena_pct", "escena"]


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    nombre = (r.get("index") or {}).get("nombre", "índice")
    filas = [{c: o.get(c) for c in _COLUMNAS} for o in r.get("observaciones", [])]
    fen = r.get("fenologia") or {}
    items = [{"label": k, "value": v} for k, v in (
        ("observaciones usadas", fen.get("observaciones_usadas")), ("pico", (fen.get("pico") or {}).get("valor")),
        ("fecha del pico", (fen.get("pico") or {}).get("fecha")), ("mínimo", (fen.get("minimo") or {}).get("valor")),
        ("amplitud", fen.get("amplitud")), ("tendencia por año", fen.get("tendencia_por_anio"))) if v is not None]
    return geo_result([table(_COLUMNAS, filas, name=f"Serie de {nombre}"),
                       stats(items, name=f"Fenología de {nombre}")], facts=r)


def registrar(mcp, wrap, provider, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon", "Point"]},
                            outputs=["table", "stats"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_time_series(
        aoi_geojson: dict,
        index: Literal["ndvi", "ndwi", "ndbi", "ndmi", "nbr", "mndwi", "evi", "savi", "bsi"] = "ndvi",
        date_from: str | None = None,
        date_to: str | None = None,
        max_cloud_pct: float = 60.0,
        collection: Literal["sentinel-2-l2a", "landsat-c2-l2", "hls", "hls2-s30", "hls2-l30"] = "sentinel-2-l2a",
    ) -> dict[str, Any]:
        """SERIE DE TIEMPO de un índice en una zona (por defecto el último año): por cada fecha la media,
        p10/p50/p90 y el % de píxeles válidos tras quitar nubes; el agregado MENSUAL (mediana) y la
        FENOLOGÍA: pico (fecha y valor), mínimo, amplitud, tendencia por año (Theil–Sen) y meses sin datos.
        Sirve para: distinguir cultivo perenne (cacao, café: curva estable) de pasto o cultivo anual
        (picos y caídas), ver cuándo empezó una pérdida de vegetación, comparar temporadas secas. Hasta 3
        años y 24 fechas (repartidas si hay más); en Sentinel-2 los Andes y la Amazonía son nublados: las
        fechas con < 20 % de píxeles válidos no entran en el mensual (se listan igual). En zonas nubladas usa
        collection="hls": Landsat 8/9 y Sentinel-2 armonizados a 30 m (NASA HLS v2), muchas más fechas."""
        return resultado(wrap(run_time_series, provider, aoi_geojson, limits, index=index, date_from=date_from,
                              date_to=date_to, max_cloud_pct=float(max_cloud_pct), collection=collection))
