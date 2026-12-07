"""Geocodificación de DIRECCIONES: la petición y la lectura de cada proveedor, como hechos.

Por qué (2026-11-29, demo con datos de Terrnova): con Nominatim, «Calle 35 # 6-29, Bogotá» caía en el
eje de la Calle 35 en otro barrio, y las herramientas `*_en_punto` (avalúo, estrato, lote) respondían
por el predio equivocado. Medido: el World GeocodeServer de Esri da esa dirección como `PointAddress`
(la placa) con puntaje 95,53. Aquí no se elige ni se corrige nada: se entrega lo que dice el
proveedor (punto, dirección normalizada, puntaje y tipo de coincidencia, con lo que ese tipo
significa) para que quien pide juzgue qué tan preciso es.

Proveedor por variable de entorno (`LUGARES_DIRECCIONES_PROVEEDOR`): `esri` (por defecto) o
`nominatim`. Con Esri, `LUGARES_ARCGIS_API_KEY` (o `ARCGIS_API_KEY`) se envía como token; sin ella
se usa el acceso anónimo del servicio, que no permite guardar los resultados.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any

ESRI_URL = os.environ.get(
    "LUGARES_ESRI_URL", "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer").rstrip("/")
PROVEEDORES = ("esri", "nominatim")

#: Lo que significa cada tipo de coincidencia de Esri (`Addr_type`), según su documentación. Es un hecho
#: de la fuente: dice si el punto es la placa, una interpolación o solo la calle o la ciudad.
SIGNIFICADO_ESRI = {
    "PointAddress": "la placa o el predio de esa dirección (punto medido, la coincidencia más precisa)",
    "Subaddress": "una unidad dentro de una dirección (apartamento, local, bloque)",
    "StreetAddress": "posición INTERPOLADA sobre el tramo de calle por su numeración (aproximada)",
    "StreetAddressExt": "posición interpolada fuera del rango de numeración del tramo (aproximada)",
    "StreetInt": "el cruce de dos vías",
    "StreetMidBlock": "el punto medio de un tramo de vía, no una placa",
    "StreetBetween": "un punto entre dos cruces de la vía, no una placa",
    "StreetName": "la vía sin el número: un punto en algún lugar de su eje, NO la dirección pedida",
    "DistanceMarker": "un punto de referencia kilométrico de una vía",
    "POI": "un lugar de interés (negocio, sitio, hito)",
    "Postal": "el centro de un código postal",
    "PostalExt": "el centro de un código postal extendido",
    "PostalLoc": "un código postal combinado con una localidad",
    "Locality": "el centro de una ciudad, barrio o división administrativa, no una dirección",
    "LatLong": "unas coordenadas escritas en el texto",
    "XY-XY": "unas coordenadas escritas en el texto",
}

#: El tipo de objeto de OSM que devolvió Nominatim (`addresstype`) dice si es la placa o solo la vía.
SIGNIFICADO_NOMINATIM = {
    "house": "un edificio o placa concreta de OSM",
    "building": "un edificio de OSM",
    "road": "el eje de la vía, NO la placa pedida (OSM no tiene esa numeración)",
    "neighbourhood": "el centro de un barrio, no una dirección",
    "suburb": "el centro de un barrio o sector, no una dirección",
    "city": "el centro de una ciudad, no una dirección",
}


def proveedor() -> str:
    """El proveedor configurado; uno desconocido es un error de configuración, no se adivina otro."""
    valor = os.environ.get("LUGARES_DIRECCIONES_PROVEEDOR", "esri").strip().lower()
    if valor not in PROVEEDORES:
        raise ValueError(f"LUGARES_DIRECCIONES_PROVEEDOR={valor!r} no es uno de {PROVEEDORES}")
    return valor


def clave_esri() -> str | None:
    return (os.environ.get("LUGARES_ARCGIS_API_KEY") or os.environ.get("ARCGIS_API_KEY") or "").strip() or None


def para_guardar() -> bool:
    """`forStorage=true` solo con clave: es lo que los términos de Esri exigen para guardar resultados."""
    return bool(clave_esri()) and os.environ.get("LUGARES_ESRI_FOR_STORAGE", "").strip().lower() == "true"


def procedencia(prov: str) -> dict[str, str]:
    if prov == "nominatim":
        return {"fuente": "OpenStreetMap vía Nominatim: cartografía colaborativa, NO de una entidad oficial",
                "licencia": "ODbL 1.0 — © colaboradores de OpenStreetMap",
                "terminos": "política de uso de Nominatim: 1 petición por segundo, identificada y en caché"}
    guardar = para_guardar()
    return {
        "fuente": "ArcGIS World Geocoding Service (Esri): geocodificador comercial, NO de una entidad oficial",
        "licencia": "términos de los servicios de localización de Esri — © Esri y sus proveedores de datos",
        "terminos": ("resultados con forStorage=true (cuenta ArcGIS configurada): se pueden guardar; el uso "
                     "se cobra a esa cuenta" if guardar else
                     "resultados para uso inmediato (forStorage=false): no se deben guardar, exportar ni "
                     "redistribuir; guardarlos exige una cuenta ArcGIS con forStorage=true"),
    }


def pais_valido(codigo_pais: str | None, prov: str) -> bool:
    """Esri acepta ISO de 2 o 3 letras; Nominatim solo de 2. Varios, separados por coma."""
    if not codigo_pais:
        return True
    letras = "{2,3}" if prov == "esri" else "{2}"
    return re.fullmatch(rf"[A-Za-z]{letras}(,[A-Za-z]{letras})*", codigo_pais) is not None


def peticion_esri(texto: str, codigo_pais: str | None, limite: int) -> dict[str, Any]:
    params: dict[str, Any] = {"SingleLine": texto, "outFields": "Addr_type,Match_addr,Type", "maxLocations": limite,
                              "f": "json", "forStorage": "true" if para_guardar() else "false"}
    if codigo_pais:
        params["countryCode"] = codigo_pais.upper()
    if (clave := clave_esri()) is not None:
        params["token"] = clave
    return params


def candidatos_esri(datos: Any) -> list[dict[str, Any]]:
    if isinstance(datos, dict) and isinstance(datos.get("error"), dict):
        e = datos["error"]
        raise ValueError(f"el geocodificador respondió el error {e.get('code')}: {e.get('message')}")
    salida = []
    for c in (datos or {}).get("candidates") or []:
        loc, attrs = c.get("location") or {}, c.get("attributes") or {}
        if not isinstance(loc.get("x"), (int, float)) or not isinstance(loc.get("y"), (int, float)):
            continue
        tipo = attrs.get("Addr_type")
        ext = c.get("extent") or {}
        salida.append({
            "direccion": attrs.get("Match_addr") or c.get("address"),
            "lon": round(float(loc["x"]), 7), "lat": round(float(loc["y"]), 7),
            "puntaje": c.get("score"), "tipo_coincidencia": tipo,
            "significado": SIGNIFICADO_ESRI.get(str(tipo)),
            # qué es el lugar según Esri («Other Parks and Outdoors», «Tourist Attraction»…): entre dos
            # «Plaza De Bolívar» de Manizales con el mismo puntaje, es lo que distingue la plaza
            **({"categoria": attrs["Type"]} if attrs.get("Type") else {}),
            "bbox": [ext[k] for k in ("xmin", "ymin", "xmax", "ymax")] if all(k in ext for k in
                                                                             ("xmin", "ymin", "xmax", "ymax")) else None,
        })
    return salida


def peticion_nominatim(texto: str, codigo_pais: str | None, limite: int) -> dict[str, Any]:
    params: dict[str, Any] = {"q": texto, "format": "jsonv2", "limit": limite, "addressdetails": 1,
                              "accept-language": "es"}
    if codigo_pais:
        params["countrycodes"] = codigo_pais.lower()
    return params


def candidatos_nominatim(datos: Any) -> list[dict[str, Any]]:
    salida = []
    for x in datos if isinstance(datos, list) else []:
        if not isinstance(x, dict) or not x.get("lon") or not x.get("lat"):
            continue
        tipo = x.get("addresstype")
        salida.append({
            "direccion": x.get("display_name"),
            "lon": round(float(x["lon"]), 7), "lat": round(float(x["lat"]), 7),
            "puntaje": None,  # Nominatim no da un puntaje de coincidencia
            "tipo_coincidencia": tipo, "significado": SIGNIFICADO_NOMINATIM.get(str(tipo)),
            "bbox": None,
        })
    return salida


def capa_de_puntos(candidatos: list[dict[str, Any]], fuente: str) -> dict[str, Any]:
    """Los candidatos como puntos GeoJSON (EPSG:4326), con sus hechos como propiedades."""
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [c["lon"], c["lat"]]},
         "properties": {"direccion": c["direccion"], "tipo_coincidencia": c["tipo_coincidencia"],
                        "puntaje": c["puntaje"], "fuente": fuente}}
        for c in candidatos]}


#: A partir de cuántos metros dos candidatos empatados son lugares distintos (no el mismo con otro punto).
EMPATE_LEJOS_M = 300


def aviso_de_empate(candidatos: list[dict[str, Any]]) -> str | None:
    """Si los mejores candidatos empatan en puntaje y están lejos entre sí, decirlo: es un hecho.

    Demo 2026-12-05 (acto 4b): «Plaza de Bolívar, Manizales» da dos candidatos con puntaje 100, la
    plaza (parque) y un «Tourist Attraction» a 2,5 km; el agente tomó el primero y midió volcanes y
    fallas desde un punto equivocado. No se elige aquí: se dice que hay empate y a qué distancia.
    """
    con_puntaje = [c for c in candidatos if isinstance(c.get("puntaje"), (int, float))]
    if len(con_puntaje) < 2:
        return None
    mejor = max(c["puntaje"] for c in con_puntaje)
    empatados = [c for c in con_puntaje if c["puntaje"] == mejor]
    if len(empatados) < 2:
        return None
    lejos = max(_metros(empatados[0], c) for c in empatados[1:])
    if lejos < EMPATE_LEJOS_M:
        return None
    return (f"{len(empatados)} candidatos empatan con el puntaje más alto ({mejor}) y están hasta a "
            f"{lejos / 1000:.1f} km entre sí: son lugares distintos. El primero no es más probable que los "
            "otros; distínguelos por `direccion` y `categoria`, o pregunta al usuario cuál es")


def _metros(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Distancia aproximada (equirrectangular) en metros entre dos candidatos: basta para «lejos»."""
    lat = math.radians((a["lat"] + b["lat"]) / 2)
    dx = math.radians(b["lon"] - a["lon"]) * math.cos(lat)
    dy = math.radians(b["lat"] - a["lat"])
    return 6_371_000 * math.hypot(dx, dy)
