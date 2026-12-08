"""Tool `imagery_forest_check`: bosque y pérdida desde una fecha de corte con tres fuentes (ver bosque.py)."""

from __future__ import annotations

from typing import Any

from geo_mcp_kit import geo_meta, geo_result, raster_tiles, table
from mcp.types import ToolAnnotations

from imagery_mcp import lienzo
from imagery_mcp.bosque_chequeo import run_forest_check


def _filas(r: dict) -> list[dict]:
    filas = []
    if r.get("jrc_gfc2020"):
        j = r["jrc_gfc2020"]
        filas.append({"fuente": "JRC GFC2020", "indicador": "bosque 2020", "ha": j["bosque_2020_ha"]})
        for clave, indicador in (("perdida_hansen", "pérdida Hansen después del corte DENTRO de ese bosque"),
                                 ("deforestacion_tmf", "deforestación TMF después del corte DENTRO de ese bosque")):
            por_anio = j.get(f"{clave}_despues_del_corte_en_este_bosque_ha_por_anio")
            if por_anio is not None:
                filas.append({"fuente": "JRC GFC2020 × " + clave.split("_")[1].upper(), "indicador": indicador,
                              "ha": round(sum(por_anio.values()), 2)})
    h = r.get("hansen")
    if h:
        filas.append({"fuente": f"Hansen (dosel ≥ {h['umbral_dosel_pct']} %)", "indicador": "bosque al corte",
                      "ha": h["bosque_al_corte_ha"]})
        filas.append({"fuente": "Hansen", "indicador": "pérdida después del corte",
                      "ha": round(sum(h["perdida_despues_del_corte_ha_por_anio"].values()), 2)})
    t = r.get("tmf")
    if t:
        filas.append({"fuente": "JRC TMF", "indicador": "bosque húmedo 2020", "ha": t["bosque_humedo_2020_ha"]})
        filas.append({"fuente": "JRC TMF", "indicador": "deforestación después del corte",
                      "ha": round(sum(t.get("deforestacion_despues_del_corte_ha_por_anio", {}).values()), 2)})
    return filas


def resultado(r: dict) -> dict:
    if r.get("error"):
        return r
    ras = r["raster"]
    leyenda = lienzo.leyenda_categorias("bosque", [
        {"label": "bosque 2020 (JRC) sin pérdida posterior", "index": 2},
        {"label": f"pérdida de dosel después de {r['anio_de_corte']} en bosque", "index": 3},
        {"label": "pérdida después del corte fuera del bosque JRC", "index": 1}])
    return geo_result([raster_tiles(f"Bosque y pérdida desde {r['anio_de_corte']}", ras["url_template"],
                                    bounds=ras.get("bounds"), legend=leyenda),
                       table(["fuente", "indicador", "ha"], _filas(r), name="Bosque y pérdida por fuente")],
                      facts={k: v for k, v in r.items() if k != "raster"})


def registrar(mcp, wrap, limits) -> None:

    @mcp.tool(meta=geo_meta(inputs={"aoi_geojson": ["geometry", "layer_ref"]},
                            geometry_types={"aoi_geojson": ["Polygon", "MultiPolygon"]},
                            outputs=["raster_tiles", "table"], cost="high"),
              annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True), structured_output=True)
    def imagery_forest_check(aoi_geojson: dict, cutoff_date: str = "2020-12-31",
                             tree_cover_threshold: int = 10) -> dict[str, Any]:
        """BOSQUE Y PÉRDIDA DESDE UNA FECHA DE CORTE (por defecto la de la EUDR, 2020-12-31) en un predio o zona,
        con TRES fuentes globales cruzadas en la misma rejilla: JRC GFC2020 (el mapa de referencia de la
        Comisión Europea, 10 m), Hansen/UMD v1.13 (dosel 2000 y año de pérdida 2001–2025, 30 m; umbral de dosel
        `tree_cover_threshold`, 10 % = definición FAO) y JRC TMF (bosque húmedo tropical, deforestación y
        degradación por año). Devuelve hectáreas por fuente, pérdida por año después del corte, la pérdida DENTRO del
        bosque JRC 2020 (la cifra relevante para la EUDR: Hansen solo confunde palma o café con sombrío con
        bosque), acuerdo JRC–Hansen, fuentes y licencias, y un mapa. Son HECHOS: no dice si se cumple la EUDR; las alertas en
        curso (GLAD/RADD/GFW) están en Terrnova."""
        return resultado(wrap(run_forest_check, aoi_geojson, limits, cutoff_date=cutoff_date,
                              tree_cover_threshold=int(tree_cover_threshold)))
