"""Cuánto de la capa que devolvió un servicio queda FUERA de la zona que el núcleo le envió.

Navegador 2026-11-29 (gpt-5.4, Terrnova de producción): «la capacidad de uso del suelo del IGAC
recortada al límite DANE de Chía». El núcleo puso el límite en `poligono`; Terrnova devolvió las
unidades de capacidad ENTERAS que tocan el polígono (34, que se salen kilómetros del municipio; sus
hectáreas sí venían intersecadas en los atributos, las geometrías no) y el agente respondió «ya dejé
la capacidad de uso recortada a Chía». Nada le decía que no lo estaba. Esto mide ese hecho; qué
hacer con él (recortar con `ws_overlay`, decirlo, nada) lo decide el LLM.

Solo cuando el núcleo PUSO la geometría (el LLM pasó una referencia: `ds_…`, una capa, `dibujo`…):
sabe qué envió y a qué zona se refería. La medida va en una proyección acimutal de áreas iguales
centrada en la zona (área exacta en m²; las distancias y longitudes, casi exactas a escala municipal):
la fracción no depende de la latitud, como pasaría midiendo en grados.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from geo_copilot.core.logging import get_logger

logger = get_logger(__name__)

#: Por debajo de esta fracción fuera no se dice nada. No es un umbral de juicio: es la precisión del
#: cálculo. La zona enviada puede ir simplificada (tope de vértices del servicio) y el servicio
#: devuelve coordenadas redondeadas o intersecadas en otro CRS; un borde que difiere unos metros deja
#: «fuera» del orden del 0,1 % del área de un municipio. Por encima de 0,5 % ya no es redondeo.
TOLERANCIA = 0.005

#: Tope del cálculo (en memoria, sin bloquear el turno): por encima, se salta con log.
MAX_ELEMENTOS = 5000
MAX_VERTICES = 300_000

#: Referencias que no son una capa con la que recortar (`ws_overlay` no las recibe como dataset).
_SIN_CAPA = {"viewport", "punto"}


@dataclass(frozen=True)
class Zona:
    """La zona que el núcleo envió en un argumento geo, y cómo se llama para el LLM."""

    argumento: str
    referencia: str    # lo que pidió el LLM (`ds_1`, `dibujo`…)
    etiqueta: str      # «la capa «Límite DANE de Chía»»
    enviado: Any       # la geometría GeoJSON o el bbox [x0, y0, x1, y1] que recibió el servicio
    ancho_m: float | None = None  # el ancho TOTAL de un corredor


@dataclass(frozen=True)
class Medida:
    dimension: int     # 0 puntos, 1 líneas, 2 polígonos
    fraccion: float    # de la medida total (área, longitud o cuenta) que queda fuera
    salen: int         # elementos con una parte fuera (por encima de la tolerancia)
    total: int


def _geometria(geojson: dict) -> Any:
    """Geometry, Feature o FeatureCollection → una geometría shapely (las de una colección, unidas).
    `shape()` solo lee geometrías: el límite que da lugares-mcp llega como FeatureCollection y la medida
    fallaba en cada llamada (banco de imagery, 2026-12-08)."""
    import shapely
    from shapely.geometry import shape

    tipo = str(geojson.get("type") or "").lower()
    if tipo == "featurecollection":
        partes = [shape(f["geometry"]) for f in geojson.get("features") or [] if (f or {}).get("geometry")]
        return shapely.union_all(partes) if partes else shapely.Polygon()
    if tipo == "feature":
        return shape(geojson["geometry"]) if geojson.get("geometry") else shapely.Polygon()
    return shape(geojson)


def _zona_en_metros(zona: Zona) -> tuple[Any, Any] | None:
    """(la zona en la proyección de áreas iguales, la función que proyecta), o None si no es un área."""
    import shapely
    from pyproj import CRS, Transformer
    from shapely.geometry import box

    if isinstance(zona.enviado, (list, tuple)) and len(zona.enviado) == 4:
        # un rectángulo en grados: sus lados son paralelos y meridianos, curvos en la proyección
        geo = shapely.segmentize(box(*map(float, zona.enviado)), 0.01)
    elif isinstance(zona.enviado, dict) and zona.enviado.get("type"):
        geo = _geometria(zona.enviado)
    else:
        return None
    if geo.is_empty:
        return None
    c = geo.centroid
    laea = CRS.from_proj4(f"+proj=laea +lat_0={c.y} +lon_0={c.x} +datum=WGS84 +units=m +no_defs")
    tr = Transformer.from_crs("EPSG:4326", laea, always_xy=True)

    def proyectar(g: Any) -> Any:
        return shapely.transform(g, lambda xy: _xy(tr, xy))

    metros = proyectar(geo)
    if metros.geom_type in ("LineString", "MultiLineString"):
        if not zona.ancho_m:
            return None  # una línea sin ancho no tiene «adentro»
        metros = metros.buffer(zona.ancho_m / 2)
    elif metros.geom_type not in ("Polygon", "MultiPolygon"):
        return None
    return shapely.make_valid(metros), proyectar


def _xy(tr: Any, xy: Any) -> Any:
    import numpy as np

    x, y = tr.transform(xy[:, 0], xy[:, 1])
    return np.column_stack([x, y])


def _magnitud(g: Any, dimension: int) -> float:
    return float(g.area if dimension == 2 else g.length if dimension == 1 else 1.0)


def medir(fc: Any, zona: Zona) -> Medida | None:
    """Qué parte de la capa queda fuera de la zona (por área, longitud o cuenta), o None si no aplica."""
    import shapely
    from shapely.geometry import shape

    feats = [f for f in (fc or {}).get("features") or [] if isinstance(f, dict) and f.get("geometry")]
    if not feats:
        return None
    if len(feats) > MAX_ELEMENTOS:
        logger.info("[fuera_de_zona] %s elementos: no se mide (tope %s)", len(feats), MAX_ELEMENTOS)
        return None
    preparada = _zona_en_metros(zona)
    if preparada is None:
        return None
    area, proyectar = preparada
    geoms = [g for f in feats if not (g := shape(f["geometry"])).is_empty]
    if not geoms:
        return None
    if sum(int(shapely.get_num_coordinates(g)) for g in geoms) > MAX_VERTICES:
        logger.info("[fuera_de_zona] más de %s vértices: no se mide", MAX_VERTICES)
        return None
    dimension = max(int(shapely.get_dimensions(g)) for g in geoms)
    shapely.prepare(area)
    total = fuera = 0.0
    salen = cuenta = 0
    for g in geoms:
        if int(shapely.get_dimensions(g)) != dimension:
            continue
        m = proyectar(g if g.is_valid else shapely.make_valid(g))
        todo = _magnitud(m, dimension)
        afuera = (0.0 if area.covers(m) else todo if not area.intersects(m) or dimension == 0
                  else _magnitud(m.difference(area), dimension))
        total, fuera, cuenta = total + todo, fuera + afuera, cuenta + 1
        salen += bool(todo and afuera / todo > TOLERANCIA)
    return Medida(dimension, fuera / total, salen, cuenta) if total else None


def _pct(fraccion: float) -> str:
    p = fraccion * 100
    return f"{p:.0f}" if p >= 10 else f"{p:.1f}".replace(".", ",")


def texto(medida: Medida, zona: Zona, capa_id: str) -> str:
    """El hecho, en una frase, con la herramienta que dejaría solo lo de adentro."""
    if medida.dimension == 0:
        hecho = (f"esta capa trae elementos FUERA de la zona consultada: {medida.salen} de {medida.total} "
                 f"elementos quedan fuera de {zona.etiqueta}")
    else:
        que = "área" if medida.dimension == 2 else "longitud"
        hecho = (f"las geometrías de esta capa NO están recortadas a la zona consultada: el {_pct(medida.fraccion)} % "
                 f"de su {que} ({medida.salen} de {medida.total} elementos) queda fuera de {zona.etiqueta}")
    if not zona.referencia or zona.referencia in _SIN_CAPA:
        return hecho
    return (f"{hecho}; para dejar solo lo de adentro: ws_overlay(dataset_a=\"{capa_id}\", "
            f"dataset_b=\"{zona.referencia}\", mode=\"intersection\")")


def _hechos(fc: Any, zonas: list[Zona], capa_id: str) -> str | None:
    partes = []
    for zona in zonas:
        try:
            medida = medir(fc, zona)
        except Exception as exc:  # una geometría que shapely no lee: sin el hecho, no sin la capa
            logger.warning("[fuera_de_zona] no se pudo medir `%s`: %s", zona.argumento, exc, exc_info=True)
            continue
        if medida is not None and medida.fraccion > TOLERANCIA:
            partes.append(texto(medida, zona, capa_id))
    return " · ".join(partes) or None


async def fuera_de_la_zona(fc: Any, zonas: list[Zona] | None, capa_id: str) -> str | None:
    """El hecho de que la capa se sale de la(s) zona(s) enviada(s), o None si cabe (o no aplica)."""
    if not zonas or not isinstance(fc, dict):
        return None
    return await asyncio.to_thread(_hechos, fc, zonas, capa_id)
