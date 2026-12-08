"""Tool `imagery_find_pairs`: los mejores pares de escenas antes/después de un hito (ver pares.py)."""

from __future__ import annotations

from typing import Any, Literal

from geo_mcp_kit import geo_meta, geo_result, table
from mcp.types import ToolAnnotations

from imagery_mcp.pares import run_find_pairs

_COLUMNAS = ["fecha_a", "nubes_a_pct", "fecha_b", "nubes_b_pct", "misma_geometria", "desfase_estacion_dias",
             "cobertura_aoi_pct", "scene_a", "scene_b"]


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    filas = [{c: p.get(c) for c in _COLUMNAS} for p in r.get("pares", [])]
    return geo_result([table(_COLUMNAS, filas, name=f"Pares antes/después de {r.get('hito')}")], facts=r)


def registrar(mcp, wrap, provider, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]}, outputs=["table"], cost="low"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_find_pairs(
        aoi_geojson: dict,
        event_date: str,
        days_before: int = 120,
        days_after: int = 120,
        max_cloud_pct: float | None = None,
        collection: Literal["sentinel-2-l2a", "landsat-c2-l2"] = "sentinel-2-l2a",
        n: int = 5,
    ) -> dict[str, Any]:
        """PARES DE ESCENAS antes/después de un hito (un incendio, una inundación, una obra, el corte de
        la EUDR 2020-12-31) para medir un cambio sin engañarse: cada par trae fechas, % de nubes, si las
        dos escenas son de la misma tesela/órbita, cuántos días las separa en el calendario (misma época
        del año = no se confunde la estación seca con pérdida) y cobertura del AOI. Solo pares con
        radiometría comparable. Busca en `days_before` días antes y `days_after` después del hito. Luego
        se pasa `scene_a`/`scene_b` a imagery_change para medir el cambio."""
        return resultado(wrap(run_find_pairs, provider, aoi_geojson, event_date, limits,
                              days_before=int(days_before), days_after=int(days_after),
                              max_cloud_pct=max_cloud_pct, collection=collection, n=int(n)))
