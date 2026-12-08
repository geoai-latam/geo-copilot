"""PARES antes/después para medir un cambio: dado un hito (un incendio, una inundación, la fecha de
corte de la EUDR, el inicio de una obra), las parejas de escenas que mejor lo encuadran.

Un buen par tiene: las dos escenas con poca nube y conteniendo el AOI, la MISMA tesela/órbita (misma
geometría de observación), la misma época del año (no confundir la estación seca con una pérdida) y
la misma radiometría (si no, la diferencia es un artefacto). Se devuelven los HECHOS de cada par y un
orden propuesto; el agente decide cuál usar y lo pasa a `imagery_change` con `scene_a`/`scene_b`.

Idea de `stac_find_pairs` de chuk-mcp-stac (IBM, Apache-2.0); la implementación es propia.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from imagery_mcp.aoi import aoi_bbox, bbox_polygon, check_aoi

_TESELA = re.compile(r"_T(\d{2}[A-Z]{3})_")
_ORBITA = re.compile(r"_R(\d{3})_")
_LANDSAT = re.compile(r"^L[COTE]0\d_\w{4}_(\d{6})_")
_HLS = re.compile(r"^HLS\.[SL]30\.T(\d{2}[A-Z]{3})\.")
MAX_VENTANA_DIAS = 730
MAX_POR_LADO = 100


def _eng():
    from imagery_mcp import engine

    return engine


def geometria(scene_id: str) -> str | None:
    """Tesela MGRS (+ órbita relativa) de Sentinel-2, o path/row de Landsat: la geometría de vista."""
    t, o, ls = _TESELA.search(scene_id) or _HLS.match(scene_id), _ORBITA.search(scene_id), _LANDSAT.match(scene_id)
    if t:
        return f"{t.group(1)}{'/R' + o.group(1) if o else ''}"
    return f"WRS {ls.group(1)}" if ls else None


def dias_de_estacion(a: date, b: date) -> int:
    """Separación en el CALENDARIO (día del año, circular): 0 = misma época del año."""
    d = abs(a.timetuple().tm_yday - b.timetuple().tm_yday)
    return min(d, 365 - d)


def _fecha(scene: Any) -> date:
    return date.fromisoformat(str(scene.datetime)[:10])


def _candidatas(provider: Any, bbox: Any, d0: date, d1: date, nubes: float, collection: str | None) -> list:
    from imagery_mcp.operaciones import _con_coleccion

    if d1 < d0:
        return []
    escenas = provider.search(bbox_polygon(bbox), d0.isoformat(), d1.isoformat(), nubes, MAX_POR_LADO,
                              **_con_coleccion(collection))
    vistas: dict[tuple, Any] = {}
    for s in escenas:   # una por día y geometría: las teselas solapadas no son observaciones distintas
        clave = (_fecha(s), geometria(s.id))
        if clave not in vistas or s.cloud_pct < vistas[clave].cloud_pct:
            vistas[clave] = s
    return list(vistas.values())


def _par(a: Any, b: Any, hito: date, bbox: Any) -> dict:
    from imagery_mcp.radiometria import radiometry

    fa, fb = _fecha(a), _fecha(b)
    misma_geometria = geometria(a.id) is not None and geometria(a.id) == geometria(b.id)
    estacion = dias_de_estacion(fa, fb)
    compatible = radiometry(a) == radiometry(b)
    cobertura = min(100.0 if a.contains(bbox) else a.coverage_pct(bbox),
                    100.0 if b.contains(bbox) else b.coverage_pct(bbox))
    # Orden propuesto (menor es mejor): nubes, más desfase de estación, otra geometría, lejanía al hito.
    puntaje = (a.cloud_pct + b.cloud_pct + 0.5 * estacion + (0 if misma_geometria else 25)
               + 0.05 * ((hito - fa).days + (fb - hito).days) + (100.0 - cobertura))
    return {
        "scene_a": a.id, "fecha_a": fa.isoformat(), "nubes_a_pct": round(a.cloud_pct, 1),
        "scene_b": b.id, "fecha_b": fb.isoformat(), "nubes_b_pct": round(b.cloud_pct, 1),
        "dias_antes_del_hito": (hito - fa).days, "dias_despues_del_hito": (fb - hito).days,
        "misma_geometria": misma_geometria, "geometria": geometria(a.id) if misma_geometria else None,
        "desfase_estacion_dias": estacion, "cobertura_aoi_pct": round(cobertura, 1),
        "radiometria_compatible": compatible, "_puntaje": puntaje,
    }


def run_find_pairs(provider: Any, aoi_geojson: dict, event_date: str, limits: Any, *,
                   days_before: int = 120, days_after: int = 120, max_cloud_pct: float | None = None,
                   collection: str | None = None, n: int = 5) -> dict:
    eng = _eng()
    try:
        hito = date.fromisoformat(str(event_date)[:10])
    except ValueError:
        raise eng.ImageryError(f"«{event_date}» no es una fecha válida (YYYY-MM-DD)") from None
    if not (1 <= days_before <= MAX_VENTANA_DIAS and 0 <= days_after <= MAX_VENTANA_DIAS):
        raise eng.ImageryError(f"las ventanas van de 1 a {MAX_VENTANA_DIAS} días antes y de 0 a {MAX_VENTANA_DIAS} después")
    bbox = aoi_bbox(aoi_geojson)
    check_aoi(bbox, limits)
    nubes = eng._effective_cloud(max_cloud_pct, limits)
    hoy = date.today()
    antes = _candidatas(provider, bbox, hito - timedelta(days=days_before), hito - timedelta(days=1), nubes, collection)
    despues = _candidatas(provider, bbox, hito + timedelta(days=1 if days_after else 0),
                          min(hoy, hito + timedelta(days=days_after)), nubes, collection)
    pares = sorted((_par(a, b, hito, bbox) for a in antes for b in despues if a.id != b.id),
                   key=lambda p: p["_puntaje"])
    validos = [p for p in pares if p["radiometria_compatible"]]
    for p in pares:
        p.pop("_puntaje")
    return {
        "hito": hito.isoformat(), "nubes_max_pct": nubes,
        "escenas_antes": len(antes), "escenas_despues": len(despues),
        "pares": validos[: max(1, min(int(n), 10))],
        "pares_descartados_por_radiometria": len(pares) - len(validos),
        "como_usarlos": "pasa scene_a y scene_b a imagery_change (o imagery_burn_severity) para medir el cambio",
        "sin_pares": None if validos else _por_que_no_hay(antes, despues, nubes, hito, hoy, days_after),
    }


def _por_que_no_hay(antes: list, despues: list, nubes: float, hito: date, hoy: date, days_after: int) -> str:
    if hito >= hoy and days_after:
        return "el hito es de hoy o futuro: todavía no hay escenas después"
    lado = "antes" if not antes else "después" if not despues else None
    if lado:
        return f"no hay escenas {lado} del hito con nubes < {nubes:g} %: amplía la ventana o sube max_cloud_pct"
    return "las escenas de antes y de después no son radiométricamente comparables"
