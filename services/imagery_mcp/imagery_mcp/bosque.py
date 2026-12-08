"""BOSQUE Y PÉRDIDA DESDE UNA FECHA DE CORTE (EUDR: 2020-12-31) con TRES fuentes globales abiertas, leídas
en la misma rejilla del AOI para poder cruzarlas:

- JRC GFC2020 V4 (10 m): el mapa de bosque al 31-12-2020 que la Comisión Europea publicó como referencia
  de la EUDR. 1 = bosque. Un COG global: https://jeodpp.jrc.ec.europa.eu/…/JRC_GFC2020_V4_COG.tif
- Hansen / UMD Global Forest Change v1.13 (30 m, 2000–2025): `treecover2000` (% de dosel) y `lossyear`
  (1–25 = año 2001–2025 de pérdida de dosel). Teselas de 10° en Google Cloud Storage. CC BY 4.0.
- JRC Tropical Moist Forests v1.2025 (30 m, solo trópico húmedo): `AnnualChange_2020` (1 sin perturbar,
  2 degradado), `DeforestationYear` y `DegradationYear` (año, 0 = nunca). Espejo COG de source.coop/epoch.

HECHOS, NO VEREDICTO: hectáreas de bosque 2020 según cada fuente, pérdida posterior al corte por año y
dónde coinciden. No se dice si un predio «cumple» la EUDR: eso exige geolocalización de la producción,
legalidad y diligencia debida. Las ALERTAS en curso (GLAD, RADD, GFW) no están aquí: viven en Terrnova.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

HANSEN = "https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13/Hansen_GFC-2025-v1.13_{capa}_{tesela}.tif"
#: el espejo de Epoch en source.coop (mismo sha256 que el original) primero: el servidor del JRC (jeodpp) estuvo
#: caído en las pruebas del 2026-12-08 (0 bytes en 60 s); el original queda de respaldo
JRC_GFC = ("https://data.source.coop/epoch/jrc-global-forest-cover-2020/v4/JRC_GFC2020_V4_COG.tif",
           "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/FOREST/GFC2020/LATEST/single-cog/JRC_GFC2020_V4_COG.tif")
PLAZO_S = 120   # una fuente lenta no se come el tope de 180 s de la tool: se declara no disponible
TMF = "https://data.source.coop/epoch/jrc-tmf/v1_2025/{tesela}/{capa}.tif"
PASO = 8.333333333333333e-05   # 10 m en el ecuador: la rejilla del JRC GFC2020
MAX_LADO = 2500
FUENTES = {
    "jrc_gfc2020": {"nombre": "JRC Global Forest Cover 2020 V4", "licencia": "Datos abiertos de la Comisión Europea "
                    "(Decisión 2011/833/UE), con atribución", "cita": "Colditz, R. et al. (2026): Global map of forest cover "
                    "2020 - version 4. European Commission, JRC. http://data.europa.eu/89h/cf7c49ea-8f00-4c5a-bd40-6f25dc341580"},
    "hansen": {"nombre": "Hansen/UMD/Google/USGS/NASA Global Forest Change 2000–2025 v1.13", "licencia": "CC BY 4.0",
               "cita": "Hansen, M. C. et al. 2013. Science 342: 850–53. Datos v1.13."},
    "tmf": {"nombre": "JRC Tropical Moist Forests v1.2025 (espejo COG de Epoch en source.coop)",
            "licencia": "Datos abiertos Copernicus/JRC, con atribución; reempaquetado por Epoch sin cambiar valores",
            "cita": "Vancutsem, C. et al. 2021. Science Advances 7: eabe1603."},
}


def _eng():
    from imagery_mcp import engine

    return engine


def _teselas_10(bbox: tuple) -> list[tuple[int, int]]:
    """(lat del borde norte, lon del borde oeste) de las teselas de 10° que tocan el bbox."""
    # la tesela de borde norte n cubre [n − 10, n): hace falta n > lat mínima y n − 10 < lat máxima
    norte = range(math.floor(bbox[1] / 10) * 10 + 10, math.ceil(bbox[3] / 10) * 10 + 1, 10)
    oeste = range(math.floor(bbox[0] / 10) * 10, math.ceil(bbox[2] / 10) * 10, 10)
    return [(n, o) for n in norte for o in oeste]


def nombre_hansen(n: int, o: int) -> str:
    return f"{abs(n):02d}{'N' if n >= 0 else 'S'}_{abs(o):03d}{'E' if o >= 0 else 'W'}"


def nombre_tmf(n: int, o: int) -> str:
    return f"{'N' if n >= 0 else 'S'}{abs(n)}_{'E' if o >= 0 else 'W'}{abs(o)}"


def rejilla(bbox: tuple) -> tuple[Any, int, int]:
    """La rejilla común (EPSG:4326, 10 m o más gruesa si el AOI pasa de MAX_LADO píxeles de lado)."""
    from rasterio.transform import from_origin

    paso = PASO * max(1, math.ceil(max(bbox[2] - bbox[0], bbox[3] - bbox[1]) / PASO / MAX_LADO))
    ancho, alto = max(1, math.ceil((bbox[2] - bbox[0]) / paso)), max(1, math.ceil((bbox[3] - bbox[1]) / paso))
    return from_origin(bbox[0], bbox[3], paso, paso), alto, ancho


def leer_en_rejilla(url: str, tr: Any, alto: int, ancho: int, relleno: int = 0) -> np.ndarray | None:
    """La capa reproyectada (vecino más cercano) a la rejilla; None si el archivo no existe (fuera de cobertura)."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.vrt import WarpedVRT

    try:
        with rasterio.Env(**_eng()._GDAL_ENV), rasterio.open(url) as src, WarpedVRT(
                src, crs="EPSG:4326", transform=tr, width=ancho, height=alto, resampling=Resampling.nearest,
                nodata=relleno) as vrt:
            return vrt.read(1)
    except RasterioIOError as exc:
        if "404" in str(exc) or "No such file" in str(exc) or "not recognized" in str(exc):
            return None
        raise _eng().ImageryError(f"no se pudo leer {url.rsplit('/', 1)[-1]}: {str(exc)[:140]}") from exc


def leer_primera(urls: tuple[str, ...], tr: Any, alto: int, ancho: int) -> np.ndarray | None:
    """La primera copia que se deje leer (espejo, luego original); el último error sube si fallan todas."""
    error: Exception | None = None
    for url in urls:
        try:
            return leer_en_rejilla(url, tr, alto, ancho)
        except _eng().ImageryError as exc:
            error = exc
    raise error if error else _eng().ImageryError("sin copias de la capa")


def mosaico(plantilla: str, nombrar, capa: str, bbox: tuple, tr: Any, alto: int, ancho: int) -> np.ndarray | None:
    """Las teselas de 10° de una capa pegadas en la rejilla (el primer valor no nulo gana)."""
    partes = [leer_en_rejilla(plantilla.format(capa=capa, tesela=nombrar(n, o)), tr, alto, ancho)
              for n, o in _teselas_10(bbox)]
    partes = [p for p in partes if p is not None]
    if not partes:
        return None
    out = partes[0].copy()
    for p in partes[1:]:
        out = np.where(out == 0, p, out)
    return out


def leer_todo(bbox: tuple) -> dict[str, Any]:
    tr, alto, ancho = rejilla(bbox)
    trabajos = {
        "jrc": lambda: leer_primera(JRC_GFC, tr, alto, ancho),
        "dosel2000": lambda: mosaico(HANSEN, nombre_hansen, "treecover2000", bbox, tr, alto, ancho),
        "perdida": lambda: mosaico(HANSEN, nombre_hansen, "lossyear", bbox, tr, alto, ancho),
        "tmf2020": lambda: mosaico(TMF, nombre_tmf, "AnnualChange_2020", bbox, tr, alto, ancho),
        "tmf_defo": lambda: mosaico(TMF, nombre_tmf, "DeforestationYear", bbox, tr, alto, ancho),
        "tmf_degr": lambda: mosaico(TMF, nombre_tmf, "DegradationYear", bbox, tr, alto, ancho),
    }
    import time
    from concurrent.futures import TimeoutError as PlazoVencido

    pool = ThreadPoolExecutor(max_workers=len(trabajos))
    futuros = {k: pool.submit(f) for k, f in trabajos.items()}
    fin, capas, errores = time.monotonic() + PLAZO_S, {}, {}
    for k, fut in futuros.items():
        try:
            capas[k] = fut.result(timeout=max(0.0, fin - time.monotonic()))
        except PlazoVencido:
            capas[k], errores[k] = None, f"no respondió en {PLAZO_S} s"
        except (_eng().ImageryError, OSError) as exc:   # una fuente caída no tumba las otras: se declara
            capas[k], errores[k] = None, str(exc)[:200]
    pool.shutdown(wait=False, cancel_futures=True)
    return {"transform": tr, "alto": alto, "ancho": ancho, "errores": errores, **capas}


def ha_por_pixel(tr: Any, alto: int) -> np.ndarray:
    """Hectáreas de cada fila de la rejilla geográfica (el píxel se encoge con la latitud)."""
    lat = tr.f + (np.arange(alto) + 0.5) * tr.e
    lado_m = abs(tr.a) * 111_320.0
    return (lado_m * np.cos(np.radians(lat)) * abs(tr.e) * 110_574.0 / 1e4)[:, None]
