"""SERIE DE TIEMPO de un índice sobre un AOI: una observación por fecha (media, p10, p90 y % de píxeles
válidos tras la máscara de nubes), el agregado mensual (mediana) y los hechos de fenología (pico,
mínimo, amplitud, tendencia por Theil–Sen, meses sin datos).

Para lo que una sola fecha no responde: ¿es un cultivo perenne (cacao, café) o un pasto?, ¿cuándo
empezó a perder vegetación este predio?, ¿la sequía de este año es peor que la del anterior?

Topes para la memoria del servicio: 24 fechas y lectura reducida si el AOI pasa de ~10 km de lado.
Ideas de `time_series` de stac-eo-mcp (MIT): una escena por día, % de píxeles válidos, tope de fechas.
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

import numpy as np

from imagery_mcp import bandmath
from imagery_mcp.aoi import aoi_bbox, bbox_polygon, check_aoi, dentro_del_aoi
from imagery_mcp.lectura import leer_bandas
from imagery_mcp.pares import geometria

MAX_FECHAS = 24
MAX_LADO_PX = 1000
MAX_DIAS = 3 * 366
MIN_VALIDOS_PCT = 20.0


def _eng():
    from imagery_mcp import engine

    return engine


def expresion_de(index: str) -> tuple[str, dict[str, Any]]:
    """La fórmula de un índice normalizado (NDVI…) o de una receta (EVI…), con su ficha."""
    from imagery_mcp.radiometria import INDICES

    clave = (index or "ndvi").lower()
    if clave in INDICES:
        a, b = INDICES[clave]["bandas"]
        return f"({a} - {b}) / ({a} + {b})", {**INDICES[clave], "dominio": (-1.0, 1.0)}
    if clave in bandmath.RECETAS:
        return bandmath.RECETAS[clave]["expr"], bandmath.RECETAS[clave]
    raise _eng().ImageryError(f"índice desconocido: {index!r}; válidos: {', '.join([*INDICES, *bandmath.RECETAS])}")


def elegir_fechas(escenas: list, bbox: Any) -> tuple[list, int]:
    """Una escena por día y geometría (la menos nublada), las que cubren el AOI y, si son más de
    MAX_FECHAS, repartidas en el periodo (la menos nublada de cada tramo). Devuelve (escenas, omitidas)."""
    por_dia: dict[tuple, Any] = {}
    for s in escenas:
        if not (s.contains(bbox) or s.coverage_pct(bbox) >= 80):
            continue
        clave = (str(s.datetime)[:10], geometria(s.id))
        if clave not in por_dia or s.cloud_pct < por_dia[clave].cloud_pct:
            por_dia[clave] = s
    unicas = sorted(por_dia.values(), key=lambda s: str(s.datetime))
    if len(unicas) <= MAX_FECHAS:
        return unicas, 0
    tramos = np.array_split(np.arange(len(unicas)), MAX_FECHAS)
    elegidas = [min((unicas[i] for i in t), key=lambda s: s.cloud_pct) for t in tramos if len(t)]
    return elegidas, len(unicas) - len(elegidas)


def _observacion(provider: Any, scene: Any, arbol: Any, usadas: list[str], dominio: Any, bbox: Any,
                 limits: Any, aoi: dict) -> dict:
    fila: dict[str, Any] = {"fecha": str(scene.datetime)[:10], "escena": scene.id,
                            "nubes_escena_pct": round(scene.cloud_pct, 1)}
    try:
        leidas = leer_bandas(provider, scene, usadas, bbox, limits, max_lado_px=MAX_LADO_PX)
        datos = bandmath.evaluar(arbol, leidas.valores)
        dentro = dentro_del_aoi(datos.shape, aoi, leidas.transform, leidas.crs)
        datos = np.where(dentro, datos, np.nan)
        bandmath.fuera_de_dominio(datos, dominio)
    except _eng().ImageryError as exc:
        return {**fila, "error": str(exc)[:200]}
    validos = datos[np.isfinite(datos)]
    fila["validos_pct"] = round(100.0 * validos.size / max(1, int(dentro.sum())), 1)   # del polígono, no del recuadro
    if validos.size:
        fila.update(media=round(float(validos.mean()), 4), p10=round(float(np.percentile(validos, 10)), 4),
                    p50=round(float(np.percentile(validos, 50)), 4), p90=round(float(np.percentile(validos, 90)), 4))
    return fila


def theil_sen_por_anio(fechas: list[date], valores: list[float]) -> float | None:
    """Pendiente robusta (mediana de las pendientes entre pares), en unidades del índice por año."""
    if len(fechas) < 4:
        return None
    x = np.array([(f - fechas[0]).days / 365.25 for f in fechas])
    y = np.array(valores)
    i, j = np.triu_indices(len(x), k=1)
    dx = x[j] - x[i]
    ok = dx > 0
    return round(float(np.median((y[j] - y[i])[ok] / dx[ok])), 4) if ok.any() else None


def fenologia(obs: list[dict], d0: date, d1: date) -> dict:
    """Hechos de la curva: mensual (mediana), pico, mínimo, amplitud, tendencia y meses sin datos."""
    buenas = [o for o in obs if "media" in o and o["validos_pct"] >= MIN_VALIDOS_PCT]
    por_mes: dict[str, list[float]] = defaultdict(list)
    for o in buenas:
        por_mes[o["fecha"][:7]].append(o["media"])
    mensual = {m: round(float(np.median(v)), 4) for m, v in sorted(por_mes.items())}
    meses, m = [], date(d0.year, d0.month, 1)
    while m <= d1:
        meses.append(m.strftime("%Y-%m"))
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    hechos: dict[str, Any] = {"mensual": mensual, "meses_sin_datos": [x for x in meses if x not in mensual],
                              "observaciones_usadas": len(buenas)}
    if buenas:
        pico = max(buenas, key=lambda o: o["media"])
        valle = min(buenas, key=lambda o: o["media"])
        hechos.update(pico={"fecha": pico["fecha"], "valor": pico["media"]},
                      minimo={"fecha": valle["fecha"], "valor": valle["media"]},
                      amplitud=round(pico["media"] - valle["media"], 4),
                      tendencia_por_anio=theil_sen_por_anio([date.fromisoformat(o["fecha"]) for o in buenas],
                                                            [o["media"] for o in buenas]))
    return hechos


def _periodo(date_from: str | None, date_to: str | None) -> tuple[date, date]:
    eng = _eng()
    try:
        d1 = date.fromisoformat(date_to[:10]) if date_to else date.today()
        d0 = date.fromisoformat(date_from[:10]) if date_from else d1 - timedelta(days=365)
    except ValueError:
        raise eng.ImageryError("fechas inválidas: usa YYYY-MM-DD") from None
    if not (0 < (d1 - d0).days <= MAX_DIAS):
        raise eng.ImageryError(f"el periodo va de 1 día a {MAX_DIAS // 366} años (date_from < date_to)")
    return d0, d1


def run_time_series(provider: Any, aoi_geojson: dict, limits: Any, *, index: str = "ndvi",
                    date_from: str | None = None, date_to: str | None = None, max_cloud_pct: float = 60.0,
                    collection: str | None = None) -> dict:
    expr, ficha = expresion_de(index)
    arbol, usadas = bandmath.analizar(expr, set(bandmath_universo()))
    bbox = aoi_bbox(aoi_geojson)
    check_aoi(bbox, limits)
    d0, d1 = _periodo(date_from, date_to)
    escenas = buscar_escenas(provider, bbox, d0, d1, max_cloud_pct, collection)
    elegidas, omitidas = elegir_fechas(escenas, bbox)
    if not elegidas:
        raise _eng().ImageryError(f"no hay escenas que cubran el AOI entre {d0} y {d1} con nubes < "
                                  f"{max_cloud_pct:g} %: amplía el periodo o sube max_cloud_pct")
    with ThreadPoolExecutor(max_workers=3) as pool:
        obs = list(pool.map(lambda s: _observacion(provider, s, arbol, usadas, ficha.get("dominio"), bbox, limits, aoi_geojson),
                            elegidas))
    return {
        "index": {"id": index, "nombre": ficha["nombre"], "formula": expr, "lectura": ficha.get("lectura")},
        "periodo": {"desde": d0.isoformat(), "hasta": d1.isoformat()},
        "observaciones": obs,
        "fenologia": fenologia(obs, d0, d1),
        "muestreo": {"escenas_encontradas": len(escenas), "fechas_analizadas": len(elegidas),
                     "fechas_omitidas_por_tope": omitidas, "tope_fechas": MAX_FECHAS,
                     "min_validos_pct": MIN_VALIDOS_PCT, "lectura_reducida_si_lado_px_mayor_que": MAX_LADO_PX},
    }


def buscar_escenas(provider: Any, bbox: Any, d0: date, d1: date, max_cloud_pct: float,
                   collection: str | None) -> list:
    """Las escenas del periodo; `collection="hls"` junta HLS Sentinel-2 y HLS Landsat (armonizados a
    30 m: la serie más densa, una fecha cada 2–3 días antes de nubes)."""
    from imagery_mcp.operaciones import _con_coleccion
    from imagery_mcp.providers import HLS

    colecciones = HLS if collection == "hls" else (collection,)
    escenas: list = []
    for c in colecciones:
        escenas += provider.search(bbox_polygon(bbox), d0.isoformat(), d1.isoformat(), max_cloud_pct, 200,
                                   **_con_coleccion(c))
    return escenas


def bandmath_universo() -> set[str]:
    from imagery_mcp.tools_bandmath import UNIVERSO

    return UNIVERSO
