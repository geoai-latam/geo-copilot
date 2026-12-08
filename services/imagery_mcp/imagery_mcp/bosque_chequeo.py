"""El chequeo de bosque desde una fecha de corte (ver bosque.py): cifras por fuente, pérdida posterior al
corte por año y acuerdo entre fuentes, sobre el AOI recortado a su polígono."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np

from imagery_mcp import bosque, lienzo
from imagery_mcp.aoi import aoi_bbox, check_lado

#: categorías del mapa → índice de color tab10 (2 verde, 1 naranja, 3 rojo)
BOSQUE_SIN_PERDIDA, PERDIDA_FUERA_DE_JRC, PERDIDA_EN_BOSQUE = 2, 1, 3


def _eng():
    from imagery_mcp import engine

    return engine


def _mascara_aoi(aoi: dict, tr: Any, alto: int, ancho: int) -> np.ndarray:
    from imagery_mcp.terreno import mascara_aoi

    return mascara_aoi(aoi, (alto, ancho), tr)


def _ha(mascara: np.ndarray, ha_px: np.ndarray) -> float:
    return round(float((mascara * ha_px).sum()), 2)


def _por_anio(anios: np.ndarray, mascara: np.ndarray, ha_px: np.ndarray, desde: int) -> dict[str, float]:
    sel = mascara & (anios >= desde)
    return {str(int(a)): _ha(sel & (anios == a), ha_px) for a in np.unique(anios[sel])}


def _hansen(c: dict, dentro: np.ndarray, ha_px: np.ndarray, corte: int, umbral: int) -> dict | None:
    if c["dosel2000"] is None or c["perdida"] is None:
        return None
    anio = np.where(c["perdida"] > 0, 2000 + c["perdida"].astype(int), 0)
    bosque2000 = dentro & (c["dosel2000"] >= umbral)
    bosque_corte = bosque2000 & ~((anio > 0) & (anio <= corte))
    return {"umbral_dosel_pct": umbral, "bosque_2000_ha": _ha(bosque2000, ha_px),
            "bosque_al_corte_ha": _ha(bosque_corte, ha_px),
            "perdida_despues_del_corte_ha_por_anio": _por_anio(anio, bosque_corte, ha_px, corte + 1),
            "nota": "pérdida de DOSEL (incluye plantaciones cosechadas y fuego), no necesariamente deforestación",
            "_anio": anio, "_bosque_corte": bosque_corte}


def _tmf(c: dict, dentro: np.ndarray, ha_px: np.ndarray, corte: int) -> dict | None:
    if c["tmf2020"] is None:
        return None
    humedo = dentro & np.isin(c["tmf2020"], (1, 2))
    out: dict[str, Any] = {"bosque_humedo_2020_ha": _ha(humedo, ha_px),
                           "sin_perturbar_2020_ha": _ha(dentro & (c["tmf2020"] == 1), ha_px),
                           "degradado_2020_ha": _ha(dentro & (c["tmf2020"] == 2), ha_px)}
    for clave, capa in (("deforestacion", "tmf_defo"), ("degradacion", "tmf_degr")):
        if c[capa] is not None:
            out[f"{clave}_despues_del_corte_ha_por_anio"] = _por_anio(c[capa].astype(int), humedo, ha_px, corte + 1)
    return out


def _resumen_jrc(c: dict, dentro: np.ndarray, ha_px: np.ndarray, hansen: dict | None,
                 corte: int) -> tuple[dict | None, Any]:
    if c["jrc"] is None:
        return None, None
    jrc = dentro & (c["jrc"] == 1)
    res: dict[str, Any] = {"bosque_2020_ha": _ha(jrc, ha_px)}
    if c.get("tmf_defo") is not None:
        res["deforestacion_tmf_despues_del_corte_en_este_bosque_ha_por_anio"] = _por_anio(
            c["tmf_defo"].astype(int), jrc, ha_px, corte + 1)
    if hansen is not None:
        anio, b_h = hansen["_anio"], hansen["_bosque_corte"]
        # LA cifra de la EUDR: pérdida posterior al corte DENTRO del bosque del mapa de referencia. La pérdida
        # Hansen sola confunde plantaciones (palma, café con sombrío) con bosque: piloto de 30 predios,
        # Puerto Wilches 142 ha de «pérdida» Hansen con 2,8 ha de bosque JRC
        res["perdida_hansen_despues_del_corte_en_este_bosque_ha_por_anio"] = _por_anio(anio, jrc, ha_px, corte + 1)
        res["acuerdo_con_hansen"] = {"bosque_en_ambas_ha": _ha(jrc & b_h, ha_px),
                                     "solo_jrc_ha": _ha(jrc & ~b_h, ha_px), "solo_hansen_ha": _ha(~jrc & b_h & dentro, ha_px)}
    return res, jrc


def _mapa(dentro: np.ndarray, jrc: Any, hansen: dict | None, corte: int) -> np.ndarray:
    mapa = np.full(dentro.shape, np.nan, dtype="float32")
    if jrc is not None:
        mapa[jrc] = BOSQUE_SIN_PERDIDA
    if hansen is not None:
        post = dentro & (hansen["_anio"] > corte)
        mapa[post & (jrc if jrc is not None else hansen["_bosque_corte"])] = PERDIDA_EN_BOSQUE
        if jrc is not None:
            mapa[post & ~jrc] = PERDIDA_FUERA_DE_JRC
    return mapa


def _caida(fuente: str, c: dict) -> bool:
    """¿La fuente falta porque su servidor falló (no porque no cubra la zona)?"""
    capas = {"jrc_gfc2020": ("jrc",), "hansen": ("dosel2000", "perdida"), "tmf": ("tmf2020",)}[fuente]
    return any(k in (c.get("errores") or {}) for k in capas)


def run_forest_check(aoi_geojson: dict, limits: Any, *, cutoff_date: str = "2020-12-31",
                     tree_cover_threshold: int = 10) -> dict:
    eng = _eng()
    try:
        corte = date.fromisoformat(str(cutoff_date)[:10]).year
    except ValueError:
        raise eng.ImageryError(f"«{cutoff_date}» no es una fecha válida (YYYY-MM-DD)") from None
    if not 2000 <= corte <= 2024:
        raise eng.ImageryError("la fecha de corte va de 2000 a 2024 (Hansen cubre pérdidas 2001–2025)")
    bbox = aoi_bbox(aoi_geojson)
    check_lado(bbox, 1.5, "el chequeo de bosque")
    c = bosque.leer_todo(bbox)
    if all(c[k] is None for k in ("jrc", "dosel2000", "perdida", "tmf2020")) and c.get("errores"):
        raise eng.ImageryError(f"ninguna fuente de bosque respondió: {c['errores']}")
    tr, alto, ancho = c["transform"], c["alto"], c["ancho"]
    dentro = _mascara_aoi(aoi_geojson, tr, alto, ancho)
    ha_px = np.broadcast_to(bosque.ha_por_pixel(tr, alto), (alto, ancho))
    hansen = _hansen(c, dentro, ha_px, corte, int(tree_cover_threshold))
    jrc, mascara_jrc = _resumen_jrc(c, dentro, ha_px, hansen, corte)
    tmf = _tmf(c, dentro, ha_px, corte)
    ident = lienzo.guardar(_mapa(dentro, mascara_jrc, hansen, corte), tr, "EPSG:4326", categorica=True)
    return {
        "aoi_ha": _ha(dentro, ha_px), "anio_de_corte": corte, "metros_por_pixel": round(abs(tr.a) * 111_320, 1),
        "jrc_gfc2020": jrc, "hansen": {k: v for k, v in (hansen or {}).items() if not k.startswith("_")} or None,
        "tmf": tmf or None,
        "fuentes": bosque.FUENTES,
        "fuera_de_cobertura": [k for k, v in (("jrc_gfc2020", jrc), ("hansen", hansen), ("tmf", tmf))
                               if v is None and not _caida(k, c)],
        "fuentes_no_disponibles": dict(c.get("errores") or {}),
        "no_es": "un veredicto de cumplimiento EUDR: faltan geolocalización de la producción, legalidad y diligencia "
                 "debida. Alertas en curso (GLAD, RADD, GFW): en Terrnova",
        "raster": {"url_template": lienzo.url_teselas(ident, (0, 255), "tab10"), "rescale": [0, 255], "colormap": "tab10",
                   "bounds": [bbox[0], bbox[1], bbox[2], bbox[3]]},
    }
