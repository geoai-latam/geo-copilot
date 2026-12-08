"""INUNDACIÓN POR RADAR (Sentinel-1, banda C): agua nueva entre una escena ANTES y otra DESPUÉS de un
evento, a través de las nubes. Es el método de los servicios de emergencia (UN-SPIDER, Copernicus EMS):

1. par de la MISMA órbita relativa y dirección (misma geometría de vista; si no, el cambio es de ángulo);
2. agua = VV bajo un umbral: el de Otsu sobre la escena DESPUÉS (separa los dos modos agua/tierra) o el
   que pida el agente; se declara cuál fue;
3. inundación NUEVA = agua después, VV bajó más de 3 dB y no era agua antes; agua permanente = agua en
   las dos; se retiró = agua solo antes;
4. se descartan laderas > 5° (sombra de radar, que también da VV bajo) con el DEM Copernicus.

Hectáreas por categoría y una capa: azul = agua permanente, rojo = inundación nueva, verde = se retiró.
No ve agua bajo dosel cerrado ni en ciudad (rebote doble): se advierte.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

import numpy as np

from imagery_mcp import hand, lienzo
from imagery_mcp.aoi import aoi_bbox, check_aoi, dentro_del_aoi

CAIDA_DB = -3.0
PENDIENTE_MAX = 5.0
#: Altura sobre el cauce (m) por encima de la cual no hay desborde posible (máscara HAND).
HAND_MAX = 15.0
MAX_PX = 1500   # ~17 m en un área de 25 km: deja usar las overviews del COG (a 10 m nativos no cabía en 180 s)
UMBRAL_RANGO = (-26.0, -12.0)   # donde puede caer un umbral de agua en VV (literatura: −15 a −20 dB)
UMBRAL_LITERATURA = -18.0
UMBRALES_SENSIBILIDAD = (-15.0, -18.0)   # dentro del rango de la literatura
#: categorías → índice de color de tab10 (0 azul, 2 verde, 3 rojo)
PERMANENTE, RETIRADA, NUEVA = 0, 2, 3
REFERENCIA = "UN-SPIDER Recommended Practice: Flood Mapping with Sentinel-1 (log-ratio + Otsu)"


def _eng():
    from imagery_mcp import engine

    return engine


def buscar(bbox: tuple, desde: str, hasta: str) -> list[dict]:
    """Escenas S1-RTC que TOCAN el área (no solo su centro), con su órbita relativa y dirección."""
    import httpx

    from imagery_mcp.aoi import bbox_polygon
    from imagery_mcp.radar import COLECCION, STAC

    cuerpo = {"collections": [COLECCION], "intersects": bbox_polygon(bbox), "datetime": f"{desde}/{hasta}",
              "limit": 100, "sortby": [{"field": "datetime", "direction": "asc"}]}
    try:
        r = httpx.post(STAC, json=cuerpo, timeout=60, headers={"User-Agent": "geo-copilot-imagery/1"})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise _eng().ImageryError(f"el catálogo de Sentinel-1 no respondió ({type(exc).__name__})") from exc
    return [{"id": f["id"], "fecha": str(f["properties"].get("datetime"))[:10],
             "orbita": (f["properties"].get("sat:relative_orbit"), f["properties"].get("sat:orbit_state")),
             "vv": f["assets"]["vv"]["href"], "cobertura": _cobertura(f.get("geometry"), bbox)}
            for f in r.json().get("features") or [] if "vv" in (f.get("assets") or {})]


def _cobertura(huella: dict | None, bbox: tuple, lado: int = 64) -> float:
    """Fracción del área dentro de la HUELLA real del ítem (rasterizada en una rejilla de 64×64). La caja
    del ítem no sirve: las huellas S1 son oblicuas y dos órbitas «cubrían el 100 %» las dos."""
    if not huella or huella.get("type") not in ("Polygon", "MultiPolygon"):
        return 0.0
    from rasterio.features import geometry_mask
    from rasterio.transform import from_bounds

    dentro = geometry_mask([huella], out_shape=(lado, lado), transform=from_bounds(*bbox, lado, lado), invert=True)
    return float(dentro.mean())


def elegir_par(escenas: list[dict], evento: date) -> tuple[list[dict], list[dict]]:
    """La última pasada antes y la primera después del evento, de la MISMA órbita. Entre órbitas gana la
    que más CUBRE el área (en La Mojana la órbita más cercana en fechas tocaba un 9 %), y a igual
    cobertura la del par más cercano al evento. Cada pasada son TODOS los cortes de esa fecha: una
    escena S1 es un tramo de la órbita y el área puede caer entre dos."""
    def cobertura(orb: tuple, fecha: str) -> float:
        return min(1.0, sum(e.get("cobertura", 1.0) for e in escenas if e["orbita"] == orb and e["fecha"] == fecha))

    mejor = None
    # ordenadas: con un set, el empate lo decidía el orden de hash (distinto en cada proceso)
    for orb in sorted({e["orbita"] for e in escenas}, key=str):
        fechas = sorted({e["fecha"] for e in escenas if e["orbita"] == orb})
        antes = [f for f in fechas if f < evento.isoformat()]
        despues = [f for f in fechas if f >= evento.isoformat()]
        if antes and despues:
            dist = (date.fromisoformat(despues[0]) - date.fromisoformat(antes[-1])).days
            cob = round(min(cobertura(orb, antes[-1]), cobertura(orb, despues[0])), 2)
            if mejor is None or (-cob, dist) < (-mejor[0], mejor[1]):
                mejor = (cob, dist, orb, antes[-1], despues[0])
    if mejor is None:
        raise _eng().ImageryError("no hay un par de escenas de la MISMA órbita antes y después del evento: "
                                  "amplía days_before/days_after")
    _, _, orb, fa, fd = mejor
    return ([e for e in escenas if e["orbita"] == orb and e["fecha"] == fa],
            [e for e in escenas if e["orbita"] == orb and e["fecha"] == fd])


#: Lecturas HTTP de los COG de Sentinel-1: rangos contiguos en una petición y HTTP/2 (en frío, la
#: mitad del tiempo frente a las opciones base).
_ENV_S1 = {"GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES", "GDAL_HTTP_MULTIPLEX": "YES", "GDAL_HTTP_VERSION": "2"}


def _ventana(ds: Any, bbox: tuple) -> tuple[Any, tuple[int, int], Any]:
    """Ventana del AOI en la escena, forma de salida (≤ MAX_PX de lado) y su transform."""
    from affine import Affine
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds

    from imagery_mcp.radar import factor_de_lectura

    v = from_bounds(*transform_bounds("EPSG:4326", ds.crs, *bbox), ds.transform).round_offsets().round_lengths()
    f = factor_de_lectura(max(v.width, v.height), MAX_PX)   # potencia de 2: GDAL lee la overview justa
    forma = (max(1, int(v.height / f)), max(1, int(v.width / f)))
    return v, forma, ds.window_transform(v) * Affine.scale(v.width / forma[1], v.height / forma[0])


def rejilla_de(href: str, bbox: tuple) -> Any:
    """La rejilla de lectura de un corte (solo metadatos: abre el COG, no lee píxeles), para leer
    antes, después, pendiente y HAND a la vez sobre ella."""
    eng = _eng()
    import rasterio

    from imagery_mcp.radar import _firmar

    with rasterio.Env(**eng._GDAL_ENV, **_ENV_S1), rasterio.open(_firmar(href)) as ds:
        _, forma, t = _ventana(ds, bbox)
        return eng.BandWindow(np.full(forma, np.nan, dtype="float32"), t, ds.crs, bbox)


def leer_pasada(cortes: list[dict], bbox: tuple, rejilla: Any = None) -> Any:
    """VV de una pasada: los cortes de esa fecha en una sola rejilla (el primero con dato gana), leídos
    a la vez. Sin `rejilla`, la del primer corte (y ese se lee por ventana, sin reproyectar)."""
    propia = rejilla is None
    if propia:
        rejilla = rejilla_de(cortes[0]["vv"], bbox)
    with ThreadPoolExecutor(max_workers=4) as pool:
        capas = list(pool.map(lambda ic: leer_vv(ic[1]["vv"], bbox, None if propia and ic[0] == 0 else rejilla),
                              enumerate(cortes)))
    base = capas[0]
    for otro in capas[1:]:
        hueco = ~np.isfinite(base.data)
        base.data[hueco] = otro.data[hueco]
    return base


def _nivel_overview(ds: Any, rejilla: Any) -> int | None:
    """El nivel de overview del COG (0 = 2×) que no es más grueso que la rejilla; None = resolución nativa."""
    import math

    f = abs(rejilla.transform.a) / abs(ds.res[0])
    n = int(math.floor(math.log2(f) + 1e-6)) if f >= 2 else 0
    return min(n, len(ds.overviews(1))) - 1 if n >= 1 else None


def leer_vv(href: str, bbox: tuple, rejilla: Any = None) -> Any:
    """VV en dB (NaN sin dato). Sin `rejilla`, en la de la escena (≤ MAX_PX); con ella, reproyectado
    exactamente a esa rejilla (BandWindow). Reintenta re-firmando (SAS vencido)."""
    eng = _eng()
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    from imagery_mcp.radar import _firmar

    ultimo: Exception | None = None
    for _ in range(3):
        try:
            with rasterio.Env(**eng._GDAL_ENV, **_ENV_S1), rasterio.open(_firmar(href)) as ds0:
                # sobre una rejilla más gruesa, el corte se abre en su overview (el warp no baja los 10 m)
                nivel = _nivel_overview(ds0, rejilla) if rejilla is not None else None
                ds = rasterio.open(_firmar(href), overview_level=nivel) if nivel is not None else ds0
                if rejilla is not None:
                    alto, ancho = rejilla.data.shape
                    with WarpedVRT(ds, crs=rejilla.crs, transform=rejilla.transform, width=ancho, height=alto,
                                   resampling=Resampling.bilinear, nodata=0) as vrt:
                        lineal, t, crs = vrt.read(1).astype("float64"), rejilla.transform, rejilla.crs
                    if ds is not ds0:
                        ds.close()
                else:
                    v, forma, t = _ventana(ds, bbox)
                    lineal = ds.read(1, window=v, out_shape=forma, boundless=True, fill_value=0,
                                     resampling=Resampling.average).astype("float64")
                    crs = ds.crs
            with np.errstate(divide="ignore", invalid="ignore"):
                db = 10 * np.log10(lineal)
            db[~np.isfinite(db) | (lineal <= 0)] = np.nan
            return eng.BandWindow(db.astype("float32"), t, crs, bbox)
        except Exception as exc:  # noqa: BLE001 — red/SAS: reintentar con firma nueva
            ultimo = exc
            from imagery_mcp import radar

            radar._firmador = None
    raise eng.ImageryError(f"no se pudo leer Sentinel-1: {str(ultimo)[:160]}")


def otsu(valores: np.ndarray, rango: tuple[float, float] = (-30.0, 0.0), cubos: int = 256) -> float:
    """Umbral que maximiza la varianza entre clases del histograma (Otsu 1979)."""
    v = valores[np.isfinite(valores)]
    hist, bordes = np.histogram(np.clip(v, *rango), bins=cubos, range=rango)
    centros = (bordes[:-1] + bordes[1:]) / 2
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * centros) / np.maximum(w0, 1)
    m1 = (np.sum(hist * centros) - np.cumsum(hist * centros)) / np.maximum(w1, 1)
    return float(centros[np.argmax(w0 * w1 * (m0 - m1) ** 2)])


def _umbral(despues: np.ndarray, pedido: float | None) -> tuple[float, str]:
    """El umbral de agua y por qué ese: el pedido; el de Otsu si la escena separa agua y tierra; si no
    (Otsu cae fuera del rango plausible: poca agua o ninguna), el centro de la literatura, dicho."""
    if pedido is not None:
        return float(pedido), "el pedido"
    t = otsu(despues)
    if UMBRAL_RANGO[0] < t < UMBRAL_RANGO[1]:
        return t, "Otsu sobre la escena después"
    return UMBRAL_LITERATURA, (f"Otsu dio {t:.1f} dB, fuera de lo plausible (la escena no separa agua y tierra: "
                               f"poca agua o ninguna); se usó {UMBRAL_LITERATURA:g} dB, centro de la literatura")


def _sensibilidad(a: np.ndarray, d: np.ndarray, umbral: float, pend: np.ndarray, alto: np.ndarray | None,
                  dentro: np.ndarray, ha: float) -> list[dict]:
    """Las mismas ha con otros umbrales de la literatura: la cifra depende mucho del umbral (San Jacinto del
    Cauca 2021: 7.460 ha nuevas con Otsu −12,1 dB, 4.455 con −15 y 2.217 con −18) y no hay verdad oficial
    por municipio con qué fijarlo; se entrega el rango en vez de una precisión que no existe."""
    out = []
    for u in UMBRALES_SENSIBILIDAD:
        if abs(u - umbral) < 0.5:
            continue
        m = _clasificar(a, d, u, pend, alto)
        out.append({"umbral_agua_db": u, "inundacion_nueva_ha": round(float(((m == NUEVA) & dentro).sum()) * ha, 2),
                    "agua_permanente_ha": round(float(((m == PERMANENTE) & dentro).sum()) * ha, 2)})
    return out


def _fuera(pend: np.ndarray, alto: np.ndarray | None) -> np.ndarray:
    """Lo que no puede ser inundación por desborde: ladera empinada o muy por encima de su cauce."""
    fuera = np.nan_to_num(pend, nan=0.0) > PENDIENTE_MAX
    if alto is not None:
        fuera |= np.nan_to_num(alto, nan=0.0) > HAND_MAX
    return fuera


def _clasificar(antes: np.ndarray, despues: np.ndarray, umbral: float, pend: np.ndarray,
                alto: np.ndarray | None = None) -> np.ndarray:
    mapa = np.full(antes.shape, np.nan, dtype="float32")
    ok = np.isfinite(antes) & np.isfinite(despues) & ~_fuera(pend, alto)
    agua_a, agua_d = ok & (antes < umbral), ok & (despues < umbral)
    mapa[agua_a & agua_d] = PERMANENTE
    mapa[agua_d & ~agua_a & ((despues - antes) < CAIDA_DB)] = NUEVA
    mapa[agua_a & ~agua_d] = RETIRADA
    return mapa


def _periodo(event_date: str, days_before: int, days_after: int) -> tuple[date, str, str]:
    try:
        evento = date.fromisoformat(str(event_date)[:10])
    except ValueError:
        raise _eng().ImageryError(f"«{event_date}» no es una fecha válida (YYYY-MM-DD)") from None
    return evento, (evento - timedelta(days=days_before)).isoformat(), \
        min(date.today(), evento + timedelta(days=days_after)).isoformat()


def run_flood(aoi_geojson: dict, limits: Any, *, event_date: str, days_before: int = 30, days_after: int = 15,
              water_threshold_db: float | None = None) -> dict:
    eng = _eng()
    bbox = aoi_bbox(aoi_geojson)
    check_aoi(bbox, limits)
    evento, d0, d1 = _periodo(event_date, int(days_before), int(days_after))
    antes, despues = elegir_par(buscar(bbox, d0, d1), evento)
    rej = rejilla_de(antes[0]["vv"], bbox)
    with ThreadPoolExecutor(max_workers=4) as pool:   # todo sobre la misma rejilla, a la vez
        f_a = pool.submit(leer_pasada, antes, bbox)     # su primer corte define `rej`: misma rejilla
        f_d = pool.submit(leer_pasada, despues, bbox, rej)
        f_t = pool.submit(hand.relieve_en, rej, bbox)   # pendiente y HAND de una sola lectura del DEM
        a, d, (pend, alto) = f_a.result(), f_d.result(), f_t.result()
    umbral, criterio = _umbral(d.data, water_threshold_db)
    # se mide el POLÍGONO, no su recuadro (San Jacinto del Cauca contaba la inundación del municipio vecino)
    dentro = dentro_del_aoi(a.data.shape, aoi_geojson, a.transform, a.crs)
    mapa = np.where(dentro, _clasificar(a.data, d.data, umbral, pend, alto), np.nan).astype("float32")
    n = max(1, int(dentro.sum()))
    ha = abs(a.transform.a * a.transform.e) / 1e4
    contar = {k: round(float((mapa == v).sum()) * ha, 2) for k, v in
              (("inundacion_nueva", NUEVA), ("agua_permanente", PERMANENTE), ("agua_que_se_retiro", RETIRADA))}
    ident = lienzo.guardar(mapa, a.transform, a.crs, categorica=True)
    return {
        "metodo": (f"log-ratio VV: agua < umbral y caída > {abs(CAIDA_DB):g} dB; fuera laderas > {PENDIENTE_MAX:g}° "
                   f"y terreno a más de {HAND_MAX:g} m sobre su cauce (HAND)"),
        "referencia": REFERENCIA, "evento": evento.isoformat(),
        "escena_antes": {"fecha": antes[0]["fecha"], "cortes": [e["id"] for e in antes]},
        "escena_despues": {"fecha": despues[0]["fecha"], "cortes": [e["id"] for e in despues]},
        "orbita": {"relativa": antes[0]["orbita"][0], "direccion": antes[0]["orbita"][1]},
        "cobertura_huella_pct": round(100 * min(1.0, sum(e.get("cobertura", 1.0) for e in despues)), 1),
        "umbral_agua_db": round(umbral, 2), "criterio_umbral": criterio, "ha": contar,
        "sensibilidad_al_umbral": _sensibilidad(a.data, d.data, umbral, pend, alto, dentro, ha),
        "sensibilidad_significa": "las mismas cuentas con otros umbrales plausibles (−15 a −18 dB en la literatura): "
                                  "si cambian mucho, la cifra es un RANGO, no un valor exacto; dilo así",
        "px_validos_pct": round(100.0 * int((np.isfinite(a.data) & np.isfinite(d.data) & dentro).sum()) / n, 1),
        "px_ladera_descartados_pct": round(100.0 * int(((np.nan_to_num(pend) > PENDIENTE_MAX) & dentro).sum()) / n, 1),
        "px_altos_sobre_cauce_descartados_pct": round(100.0 * int((_fuera(np.zeros_like(alto), alto) & dentro).sum()) / n, 1),
        "ha_px": round(ha, 4),
        "advertencia": "el radar no ve agua bajo bosque cerrado ni entre edificios; pavimento muy liso da falsos positivos",
        "fuente": "Sentinel-1 RTC (Planetary Computer) + DEM Copernicus GLO-30 (pendiente y HAND)",
        "raster": {"url_template": lienzo.url_teselas(ident, (0, 255), "tab10"), "rescale": [0, 255],
                   "colormap": "tab10", "bounds": eng._window_bounds4326(a, bbox)},
    }
