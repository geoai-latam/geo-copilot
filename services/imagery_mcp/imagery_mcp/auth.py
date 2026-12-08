"""Autenticación del MCP de imagery: sus scopes y su mapa tool → scope.

La mecánica (Bearer con sha256 en tiempo constante, rate limit por clave,
fail-closed) vive en `geo_mcp_kit` (S3.1); aquí solo lo propio del servicio.

- Scopes: `imagery:read` (búsqueda) · `imagery:compute` (ndvi/change/zonal/composite).
- Una tool fuera de `TOOL_SCOPES` se DENIEGA por defecto (fail-closed): toda
  tool nueva necesita su entrada aquí o responde 403.
"""

from __future__ import annotations

from collections.abc import Iterable

from geo_mcp_kit import ApiKey, RateLimiter, extract_bearer
from geo_mcp_kit import KeyRing as _KitKeyRing

SCOPE_READ = "imagery:read"
SCOPE_COMPUTE = "imagery:compute"
KNOWN_SCOPES = frozenset({SCOPE_READ, SCOPE_COMPUTE})

TOOL_SCOPES: dict[str, str] = {
    "imagery_search_scenes": SCOPE_READ,
    "imagery_ndvi": SCOPE_COMPUTE,
    "imagery_band_math": SCOPE_COMPUTE,
    "imagery_find_pairs": SCOPE_READ,
    "imagery_time_series": SCOPE_COMPUTE,
    "imagery_cloudfree_composite": SCOPE_COMPUTE,
    "imagery_burn_severity": SCOPE_COMPUTE,
    "imagery_preview": SCOPE_READ,
    "imagery_embeddings_similar": SCOPE_COMPUTE,
    "imagery_embeddings_change": SCOPE_COMPUTE,
    "imagery_embeddings_classify": SCOPE_COMPUTE,
    "imagery_flood_sar": SCOPE_COMPUTE,
    "imagery_forest_check": SCOPE_COMPUTE,
    "imagery_canopy_height": SCOPE_COMPUTE,
    "imagery_urban_growth": SCOPE_COMPUTE,
    "imagery_mining_signals": SCOPE_COMPUTE,
    "imagery_change": SCOPE_COMPUTE,
    "imagery_zonal_stats": SCOPE_COMPUTE,
    "imagery_composite": SCOPE_COMPUTE,
    # El catálogo solo lee metadatos (no calcula píxeles): scope de lectura.
    "imagery_catalog_grid": SCOPE_READ,
    "imagery_catalog_scenes": SCOPE_READ,
    "imagery_catalog_world": SCOPE_READ,
    # Ver, mirar el histograma y leer un píxel abren los COG de la escena: cómputo.
    "imagery_scene_view": SCOPE_COMPUTE,
    "imagery_band_histogram": SCOPE_COMPUTE,
    "imagery_pixel": SCOPE_COMPUTE,
    # El relieve abre los COG del DEM y calcula (la cuenca, un relleno de depresiones): cómputo.
    "imagery_terrain": SCOPE_COMPUTE,
    "imagery_watershed": SCOPE_COMPUTE,
    # Capas globales: abren COG (WorldCover, Sentinel-1) o un GeoTIFF de país (WorldPop) y calculan.
    "imagery_land_cover": SCOPE_COMPUTE,
    "imagery_population": SCOPE_COMPUTE,
    "imagery_sar": SCOPE_COMPUTE,
}


class KeyRing(_KitKeyRing):
    """KeyRing del kit con los scopes y el mapa de este servicio."""

    def __init__(self, entries: Iterable[dict]) -> None:
        super().__init__(entries, known_scopes=KNOWN_SCOPES, tool_scopes=TOOL_SCOPES)

    @classmethod
    def from_json(cls, keys_json: str) -> KeyRing:  # type: ignore[override]
        import json

        return cls(json.loads(keys_json))


__all__ = [
    "KNOWN_SCOPES", "SCOPE_COMPUTE", "SCOPE_READ", "TOOL_SCOPES",
    "ApiKey", "KeyRing", "RateLimiter", "extract_bearer",
]
