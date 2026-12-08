"""El ÁREA y las FECHAS de un análisis: el bbox del AOI, su tamaño y límites, y el rango de fechas.

Salió de `engine.py` (F4 del plan de calidad: tenía 1.303 líneas), tal cual.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from imagery_mcp.config import Limits


def _eng():
    """`engine` importa este módulo; lo que vive allí (y las pruebas sustituyen allí) se resuelve
    al usarlo."""
    from imagery_mcp import engine

    return engine


def aoi_bbox(aoi_geojson: dict) -> tuple[float, float, float, float]:  # noqa: C901
    """BBox [minx,miny,maxx,maxy] de un Geometry o FeatureCollection EPSG:4326."""
    def _coords(geom: dict):
        t = geom.get("type")
        c = geom.get("coordinates", [])
        if t == "Point":
            yield c
        elif t in ("MultiPoint", "LineString"):
            yield from c
        elif t in ("MultiLineString", "Polygon"):
            for ring in c:
                yield from ring
        elif t == "MultiPolygon":
            for poly in c:
                for ring in poly:
                    yield from ring
        elif t == "GeometryCollection":
            for g in geom.get("geometries", []):
                yield from _coords(g)

    geoms: list[dict] = []
    if aoi_geojson.get("type") == "FeatureCollection":
        geoms = [f.get("geometry") or {} for f in aoi_geojson.get("features", [])]
    elif aoi_geojson.get("type") == "Feature":
        geoms = [aoi_geojson.get("geometry") or {}]
    else:
        geoms = [aoi_geojson]

    xs: list[float] = []
    ys: list[float] = []
    for g in geoms:
        for x, y in _coords(g):
            xs.append(float(x))
            ys.append(float(y))
    if not xs:
        raise _eng().ImageryError("El AOI no contiene coordenadas")
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_area_km2(bbox: tuple[float, float, float, float]) -> float:
    """Área planar aproximada del bbox en km² (coseno de la latitud media)."""
    minx, miny, maxx, maxy = bbox
    lat = math.radians((miny + maxy) / 2)
    dx_km = (maxx - minx) * 111.32 * math.cos(lat)
    dy_km = (maxy - miny) * 110.57
    return abs(dx_km * dy_km)


def check_aoi(bbox: tuple[float, float, float, float], limits: Limits) -> None:
    area = bbox_area_km2(bbox)
    if area > limits.aoi_max_km2:
        raise _eng().ImageryError(
            f"El AOI mide {area:,.0f} km² y el límite v1 es "
            f"{limits.aoi_max_km2:,.0f} km². Reduce la zona o divide el análisis."
        )


def check_lado(bbox: tuple[float, float, float, float], grados: float, que: str) -> None:
    """Tope por LADO para las tools que leen capas globales y bajan de resolución solas: un municipio
    entero (Mocoa: ~3.800 km² de recuadro) no cabe en `aoi_max_km2`, pensado para leer Sentinel a 10 m."""
    if bbox[2] - bbox[0] < 1e-6 or bbox[3] - bbox[1] < 1e-6:
        # un punto o una línea recta: devolver «0 ha» parecería una respuesta (Albania como punto: «0 indicios»)
        raise _eng().ImageryError(f"{que} necesita un ÁREA (polígono): llegó un punto o una línea sin área. "
                                  "Pide el límite del lugar (p. ej. lugares_limite) y pásalo")
    if bbox[2] - bbox[0] > grados or bbox[3] - bbox[1] > grados:
        raise _eng().ImageryError(f"la zona pasa de {grados:g}° de lado (~{grados * 111:.0f} km): pide {que} "
                                  "de un área más pequeña o divídela")


def bbox_polygon(bbox: tuple[float, float, float, float]) -> dict:
    minx, miny, maxx, maxy = bbox
    return {"type": "Polygon", "coordinates": [[
        [minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny],
    ]]}


def default_date_range(limits: Limits) -> tuple[str, str]:
    today = datetime.now(UTC).date()
    return (str(today - timedelta(days=limits.default_lookback_days)), str(today))


def rango_fechas(date_from: str | None, date_to: str | None, limits: Limits) -> tuple[str, str]:
    """Rango ISO validado (V5 F3).

    Una fecha que no existe («2026-02-29») llegaba a STAC y volvía un 400 que el
    agente contaba como «fallo interno»; y con solo `date_from` se usaba en
    silencio la ventana reciente, ignorando lo pedido.
    """
    from datetime import date

    def leer(valor: str, nombre: str) -> date:
        try:
            return date.fromisoformat(str(valor)[:10])
        except ValueError:
            raise _eng().ImageryError(
                f"{nombre} «{valor}» no es una fecha válida: usa YYYY-MM-DD de un día que exista"
            ) from None

    hoy = datetime.now(UTC).date()
    ventana = timedelta(days=limits.default_lookback_days)
    d1 = leer(date_to, "date_to") if date_to else hoy
    d0 = leer(date_from, "date_from") if date_from else d1 - ventana
    if d0 > d1:
        raise _eng().ImageryError(f"date_from ({d0}) es posterior a date_to ({d1})")
    return str(d0), str(d1)


def geometrias(geojson: dict) -> list[dict]:
    """Las geometrías de un Geometry, Feature o FeatureCollection (el límite de lugares-mcp es una FC)."""
    if geojson.get("type") == "FeatureCollection":
        feats = geojson.get("features") or []
        return [g for f in feats if (g := (f or {}).get("geometry"))]
    if geojson.get("type") == "Feature":
        return [geojson["geometry"]] if geojson.get("geometry") else []
    return [geojson]


def mascara_area(poligonos: list, forma, transform):
    """True en los píxeles cuyo CENTRO cae en los polígonos: así se mide un área sin sesgo. Con
    all_touched cada píxel del borde contaba entero y el área salía SIEMPRE inflada (piloto EUDR
    2026-12-08: +1 % a +19 % frente al catastro en 30 predios, más en los pequeños). Un polígono
    menor que un píxel no cubre ningún centro: entonces sí cuentan los que toca."""
    from rasterio.features import geometry_mask

    m = geometry_mask(poligonos, out_shape=forma, transform=transform, invert=True, all_touched=False)
    return m if m.any() else geometry_mask(poligonos, out_shape=forma, transform=transform, invert=True,
                                           all_touched=True)


def dentro_del_aoi(forma, aoi_geojson: dict, transform, crs):
    """True dentro del POLÍGONO del AOI en una rejilla (un punto o una línea: todo True)."""
    import numpy as np
    from rasterio.features import geometry_mask
    from rasterio.warp import transform_geom

    poligonos = [transform_geom("EPSG:4326", crs, g) for g in geometrias(aoi_geojson)
                 if g.get("type") in ("Polygon", "MultiPolygon")]
    if not poligonos:
        return np.ones(forma, dtype=bool)
    return geometry_mask(poligonos, out_shape=forma, transform=transform, invert=True)


def recortar_al_aoi(datos, aoi_geojson: dict, transform, crs):
    """NaN fuera del POLÍGONO (no del recuadro): sin esto un municipio se medía con su recuadro entero
    (Nemocón: 15.800 ha «medidas» para 9.509 ha oficiales). Un punto o una línea dejan el recuadro."""
    import numpy as np

    dentro = dentro_del_aoi(datos.shape[-2:], aoi_geojson, transform, crs)
    return np.where(dentro, datos, np.nan).astype(datos.dtype)
