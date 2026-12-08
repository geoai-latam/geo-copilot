"""INDICIOS DE MINERÍA A CIELO ABIERTO O ALUVIAL: dónde la tierra cambió de verdad entre dos años y quedó como
suelo desnudo o agua. Combina piezas que ya existen:

1. CAMBIO: 1 − coseno de los embeddings AlphaEarth (10 m) del mismo píxel entre `year_a` y `year_b`.
2. QUÉ QUEDÓ: la clase ESA WorldCover 2021 de esos píxeles (60 suelo desnudo, 80 agua): la huella típica de
   un tajo, una pila o las piscinas de la minería aluvial. WorldCover es una foto de 2021: se dice.
3. ¿EN UN CAUCE? JRC Global Surface Water (1984–2021): si el píxel fue agua alguna vez, el cambio puede ser el
   río moviendo sus barras (Mocoa: el parche mayor era un río trenzado) O minería aluvial (Río Quito): sale
   aparte, nunca se esconde. Fuera de cauce, el indicio de tajo es más fuerte.
4. (opcional) PARECIDO A UNA MINA CONOCIDA: similitud con el vector medio de un polígono de ejemplo en `year_b`.

Devuelve INDICIOS con coordenadas por parche, nunca una acusación: un tajo puede ser una cantera legal, una
obra vial o un banco de arena del río. La verdad legal (títulos, solicitudes, licencias) está en el catastro
minero de la ANM y en la ANLA, disponibles en Terrnova: el agente debe cruzarla con cada parche.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from imagery_mcp import capas_globales
from imagery_mcp import embeddings as emb_mod
from imagery_mcp.aoi import aoi_bbox, check_lado
from imagery_mcp.embeddings_ops import _capa, _mascara

SUELO_DESNUDO, AGUA, CONSTRUIDO = 60, 80, 50
RADIO_ENTORNO_M = 500
MAX_PARCHES = 15
GSW = ("https://storage.googleapis.com/global-surface-water/downloads2021/occurrence/"
       "occurrence_{tesela}v1_4_2021.tif")
#: categorías del mapa → índice tab10 (3 rojo, 0 azul, 1 naranja, 4 morado)
CAMBIO_A_DESNUDO_O_AGUA, EN_CAUCE, CAMBIO_OTRO, PARECIDO_AL_EJEMPLO = 3, 0, 1, 4


def _eng():
    from imagery_mcp import engine

    return engine


def worldcover_en(emb: Any, bbox: tuple) -> np.ndarray:
    """WorldCover 2021 reproyectado (vecino más cercano) a la rejilla UTM de los embeddings; 0 = sin dato."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.vrt import WarpedVRT

    alto, ancho = emb.crudo.shape[1:]
    out = np.zeros((alto, ancho), dtype="uint8")
    with rasterio.Env(**_eng()._GDAL_ENV):
        for url in capas_globales._celdas_worldcover(bbox):
            try:
                with rasterio.open(url) as src, WarpedVRT(src, crs=emb.crs, transform=emb.transform, width=ancho,
                                                          height=alto, resampling=Resampling.nearest, nodata=0) as vrt:
                    parte = vrt.read(1)
            except RasterioIOError:
                continue   # celda de mar: no está en el bucket
            out = np.where(out == 0, parte, out)
    return out


def nombre_gsw(n: int, o: int) -> str:
    return f"{abs(o)}{'W' if o < 0 else 'E'}_{abs(n)}{'N' if n >= 0 else 'S'}"


def agua_historica_en(emb: Any, bbox: tuple) -> np.ndarray:
    """% de ocurrencia de agua 1984–2021 (JRC GSW) en la rejilla de los embeddings; 0 = nunca o sin dato."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.vrt import WarpedVRT

    from imagery_mcp.bosque import _teselas_10

    alto, ancho = emb.crudo.shape[1:]
    out = np.zeros((alto, ancho), dtype="uint8")
    with rasterio.Env(**_eng()._GDAL_ENV):
        for n, o in _teselas_10(bbox):
            try:
                with rasterio.open(GSW.format(tesela=nombre_gsw(n, o))) as src, WarpedVRT(
                        src, crs=emb.crs, transform=emb.transform, width=ancho, height=alto,
                        # 0 es un valor (nunca agua), no «sin dato»: con nodata=0 el VRT rellenaba todo con el
                        # vecino y Cerrejón entero salía «en cauce». GSW marca sin dato con 255
                        resampling=Resampling.nearest, src_nodata=255, nodata=255) as vrt:
                    parte = vrt.read(1)
            except RasterioIOError:
                continue   # tesela sin tierra
            parte[parte > 100] = 0
            out = np.maximum(out, parte)
    return out


def _area_centro(anillo: np.ndarray) -> tuple[float, float, float]:
    """Área (m², fórmula del zapato) y centroide de un anillo en coordenadas métricas."""
    x, y = anillo[:, 0], anillo[:, 1]
    cruz = x[:-1] * y[1:] - x[1:] * y[:-1]
    a = cruz.sum() / 2
    if abs(a) < 1e-9:
        return 0.0, float(x.mean()), float(y.mean())
    return abs(a), float(((x[:-1] + x[1:]) * cruz).sum() / (6 * a)), float(((y[:-1] + y[1:]) * cruz).sum() / (6 * a))


def construido_cerca(wc: np.ndarray, emb: Any, cx: float, cy: float, radio_m: float = RADIO_ENTORNO_M) -> float | None:
    """% de WorldCover «construido» a `radio_m` del centro (sobre los píxeles con dato).

    Muestra etiquetada 2026-12-08 (16 parches, ANM + imagen): las minas tuvieron 0–3,7 % (incluidas dos
    canteras con título dentro de Bogotá) y las obras urbanas 28,7–60,6 %. El embedding no las separaba."""
    col, fila = ~emb.transform * (cx, cy)
    r = radio_m / abs(emb.transform.a)
    yy, xx = np.ogrid[:wc.shape[0], :wc.shape[1]]
    validos = ((yy - fila) ** 2 + (xx - col) ** 2 <= r * r) & (wc > 0)
    n = int(validos.sum())
    return round(100.0 * int((validos & (wc == CONSTRUIDO)).sum()) / n, 1) if n else None


def parches(mascara: np.ndarray, emb: Any, cambio: np.ndarray, max_n: int = MAX_PARCHES,
            wc: np.ndarray | None = None) -> list[dict]:
    """Los parches contiguos de la máscara, de mayor a menor, con ha, centro (lon, lat), cambio medio y,
    con `wc`, el % construido a 500 m (entorno urbano)."""
    from rasterio.features import rasterize, shapes
    from rasterio.warp import transform as reproyectar

    cand = []
    for geom, _ in shapes(mascara.astype("uint8"), mask=mascara, transform=emb.transform, connectivity=8):
        anillos = [np.asarray(r, dtype="float64") for r in geom["coordinates"]]
        area, cx, cy = _area_centro(anillos[0])
        area -= sum(_area_centro(h)[0] for h in anillos[1:])
        cand.append((area, cx, cy, geom))
    cand.sort(key=lambda c: -c[0])
    out = []
    for area, cx, cy, geom in cand[:max_n]:
        lon, lat = reproyectar(emb.crs, "EPSG:4326", [cx], [cy])
        dentro = rasterize([geom], out_shape=mascara.shape, transform=emb.transform).astype(bool)
        p = {"ha": round(float(area) / 1e4, 2), "lon": round(float(lon[0]), 5), "lat": round(float(lat[0]), 5),
             "cambio_medio": round(float(np.nanmean(cambio[dentro])), 3)}
        if wc is not None:
            p["construido_500m_pct"] = construido_cerca(wc, emb, cx, cy)
        out.append(p)
    return out


def _parecido(example: dict | None, b: Any, dentro: np.ndarray, umbral: float | None) -> tuple[Any, dict | None]:
    if not example:
        return None, None
    m = _mascara(example, b) & b.valido
    if not m.any():
        raise _eng().ImageryError("el ejemplo de mina no cae dentro del AOI (o allí no hay dato)")
    filas = np.where(m.any(axis=1))[0]
    sub = b.vectores(slice(filas.min(), filas.max() + 1))[:, m[filas.min():filas.max() + 1]]
    sim = emb_mod.coseno_con(b, sub.mean(axis=1))
    u = float(umbral) if umbral is not None else float(np.nanpercentile(sim[m], 10))
    parecido = dentro & (sim >= u) & ~m
    return parecido, {"umbral_similitud": round(u, 4), "criterio": "pedido" if umbral is not None else
                      "p10 de la similitud del propio ejemplo", "ha": round(float(parecido.sum()) * emb_mod.ha_px(b), 2)}


def run_mining_signals(aoi_geojson: dict, limits: Any, *, year_a: int = 2018, year_b: int = 2024,
                       change_threshold: float = 0.3, example_geojson: dict | None = None,
                       similarity_threshold: float | None = None) -> dict:
    eng = _eng()
    if int(year_a) >= int(year_b):
        raise eng.ImageryError("year_a debe ser anterior a year_b")
    bbox = aoi_bbox(aoi_geojson)
    check_lado(bbox, 1.0, "los indicios de minería")
    a, b = emb_mod.leer(bbox, int(year_a)), emb_mod.leer(bbox, int(year_b))
    if b.crudo.shape != a.crudo.shape or b.transform != a.transform:
        raise eng.ImageryError("los dos años no comparten rejilla en esta zona (cambió la tesela de origen)")
    cambio = 1.0 - emb_mod.coseno_entre(a, b)
    dentro = _mascara(aoi_geojson, a) & np.isfinite(cambio)
    wc = worldcover_en(a, bbox)
    fuerte = dentro & (cambio >= float(change_threshold))
    desnudo_o_agua = fuerte & np.isin(wc, (SUELO_DESNUDO, AGUA))
    cauce = agua_historica_en(a, bbox) > 0
    indicio, en_cauce = desnudo_o_agua & ~cauce, desnudo_o_agua & cauce
    parecido, info_parecido = _parecido(example_geojson, b, dentro, similarity_threshold)
    ha = emb_mod.ha_px(a)
    mapa = np.full(cambio.shape, np.nan, dtype="float32")
    if parecido is not None:
        mapa[parecido] = PARECIDO_AL_EJEMPLO
    mapa[fuerte] = CAMBIO_OTRO
    mapa[en_cauce] = EN_CAUCE
    mapa[indicio] = CAMBIO_A_DESNUDO_O_AGUA
    clases = {capas_globales.CLASES.get(int(c), (str(c),))[0]: round(float((fuerte & (wc == c)).sum()) * ha, 2)
              for c in np.unique(wc[fuerte]) if c}
    return {
        "anios": [a.anio, b.anio], "umbral_cambio": float(change_threshold), "aoi_ha": round(float(dentro.sum()) * ha, 2),
        "cambio_fuerte_ha": round(float(fuerte.sum()) * ha, 2),
        "cambio_fuerte_por_cobertura_2021_ha": dict(sorted(clases.items(), key=lambda kv: -kv[1])),
        "indicio_fuera_de_cauce_ha": round(float(indicio.sum()) * ha, 2),
        "parches": parches(indicio, a, cambio, wc=wc),
        "construido_500m_pct_significa": "% de WorldCover 2021 «construido» a 500 m del parche. En una muestra "
                                         "etiquetada (16 parches) las minas tuvieron ≤4 % y las obras urbanas "
                                         "(bodegas, urbanizaciones) ≥29 %: si es alto, mira imagery_preview antes de "
                                         "llamarlo minería",
        "en_cauce_historico_ha": round(float(en_cauce.sum()) * ha, 2),
        "parches_en_cauce": parches(en_cauce, a, cambio, max_n=10),
        "en_cauce_significa": "el píxel fue agua alguna vez entre 1984 y 2021: puede ser el río moviendo sus barras "
                              "O minería aluvial en el cauce; mira imagery_preview y cruza con la ANM",
        "parecido_al_ejemplo": info_parecido,
        "es": "INDICIOS de remoción de cobertura hacia suelo desnudo o agua, no una acusación: puede ser una cantera "
              "legal, una obra o un cambio del río. Cruza cada parche con títulos y solicitudes de la ANM y licencias "
              "ANLA (Terrnova) antes de concluir",
        "aviso_worldcover": "la cobertura final es WorldCover 2021" + (" (anterior a year_b: lo abierto después no "
                                                                       "sale como suelo desnudo)" if b.anio > 2021 else ""),
        "fuentes": {"alphaearth": emb_mod.FUENTE, "worldcover": "ESA WorldCover 10 m 2021 v200, CC BY 4.0",
                    "agua_historica": "JRC Global Surface Water v1.4 (1984–2021), Pekel et al. 2016, Nature; "
                                      "datos abiertos de la Comisión Europea con atribución"},
        "raster": _capa(mapa, a, (0, 255), "tab10", bbox),
    }
