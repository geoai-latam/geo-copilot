"""lugares-mcp — de un NOMBRE de lugar a su ubicación y su límite (geocodificación), sobre geo_mcp_kit.

V5 (validando imagery): «muéstrame el NDVI de Chía en enero de 2025» terminaba en «dibuja el área de
Chía»: el agente no tenía cómo convertir un lugar nombrado en una geometría (`request_map_input` ya
lo prevé: «si tienes un geocodificador, úsalo antes»).

Dos herramientas, para que decida quien pide (el LLM) y no el servidor:
- `lugares_buscar`: los candidatos con sus hechos (qué es, nivel administrativo, dónde, si tiene
  límite). «Chía» es un municipio de Cundinamarca, su casco urbano y un pueblo de Huesca.
- `lugares_limite`: el límite (polígono) del candidato elegido, como capa — con él el NDVI, un
  recorte o un conteo operan sobre el lugar real, no sobre un rectángulo.

Y `lugares_direccion` (2026-11-29): una DIRECCIÓN a su punto, con el puntaje y el tipo de coincidencia
(placa, interpolación, solo la vía) como hechos; proveedor configurable (`direcciones.py`, Esri por defecto).

Fuente de nombres y límites: Nominatim (OpenStreetMap). Su política de uso pide identificarse (User-Agent con contacto),
máximo 1 petición por segundo y guardar en caché: se cumple aquí. En producción, `LUGARES_NOMINATIM_URL`
puede apuntar a un Nominatim propio.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any

import httpx
from geo_mcp_kit import (
    GeoMcpAuth,
    KeyRing,
    RateLimiter,
    ToolRunner,
    feature_collection,
    geo_meta,
    geo_result,
    herramientas_en_hilo,
)
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from lugares_mcp import direcciones

NOMINATIM = os.environ.get("LUGARES_NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")
USER_AGENT = os.environ.get("LUGARES_USER_AGENT", "geo-copilot/1.0 (lugares-mcp)")
#: segundos mínimos entre peticiones a Nominatim (su política: 1 por segundo como máximo)
ESPACIADO_S = float(os.environ.get("LUGARES_ESPACIADO_S", "1.0"))
TIMEOUT_S = 20.0
#: El límite SIN simplificar. Medido: con polygon_threshold=0.0005 la Localidad de Teusaquillo quedaba en
#: 9 vértices (191 reales) — una caricatura que recortaba mal; 0.00005 aún la deja en 32.
SIMPLIFICACION = 0.0
#: Los CANDIDATOS sí van simplificados (~1 km): una búsqueda de «Colombia» traería el país entero por
#: cada candidato. Por eso su área es aproximada y se llama así (Chía: 85,42 km² simplificado, 80,03 real).
UMBRAL_BUSQUEDA = 0.01
MAX_CANDIDATOS = 10
#: De dónde sale el dato, como hecho en cada respuesta. Auditoría en navegador 2026-11-03: sin él, el
#: agente llamó «límite oficial» a un límite de OSM (los servicios de datos oficiales sí dicen su fuente).
FUENTE = "OpenStreetMap vía Nominatim: cartografía colaborativa, NO de una entidad oficial"
LICENCIA = "ODbL 1.0 — © colaboradores de OpenStreetMap"

SCOPES = {"lugares_buscar": "lugares:read", "lugares_limite": "lugares:read", "lugares_direccion": "lugares:read"}
runner = ToolRunner(timeout_s=45, service="lugares-mcp")
mcp = FastMCP(
    "lugares-mcp",
    instructions="Geocodificación: de un nombre de lugar (municipio, barrio, ciudad) a sus candidatos y al "
                 "límite del elegido, y de una dirección (vía y número) a su punto.",
    stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class ErrorLugares(Exception):
    pass


# --- acceso a Nominatim: espaciado, caché e identificación --------------------------------------

_cerrojo = threading.Lock()
_ultima = 0.0
_cache: OrderedDict[tuple, Any] = OrderedDict()
_CACHE_MAX = 512


def _pedir(ruta: str, params: dict[str, Any], *, base: str | None = None) -> Any:
    """GET a Nominatim (o a `base`, p. ej. el geocodificador de direcciones), espaciado y en caché.

    El token (`token`) no entra en la clave de la caché: la respuesta es la misma con cualquiera.
    """
    base = base or NOMINATIM
    clave = (base, ruta, tuple(sorted((k, v) for k, v in params.items() if k != "token")))
    if clave in _cache:
        _cache.move_to_end(clave)
        return _cache[clave]
    global _ultima
    with _cerrojo:  # una petición a la vez y espaciadas (política de uso de Nominatim)
        espera = ESPACIADO_S - (time.monotonic() - _ultima)
        if espera > 0:
            time.sleep(espera)
        try:
            r = httpx.get(f"{base}{ruta}", params=params, headers={"User-Agent": USER_AGENT},
                          timeout=TIMEOUT_S)
        except httpx.HTTPError as exc:
            raise ErrorLugares(f"el geocodificador no respondió: {type(exc).__name__}") from exc
        finally:
            _ultima = time.monotonic()
    if r.status_code != 200:
        raise ErrorLugares(f"el geocodificador respondió HTTP {r.status_code}")
    datos = r.json()
    if isinstance(datos, dict) and "error" in datos:
        return datos  # un error dentro de un 200 (Esri: token vencido, servicio ocupado) no se guarda en caché
    _cache[clave] = datos
    if len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    return datos


def _ref(x: dict) -> str:
    return f"{str(x.get('osm_type') or '?')[:1].upper()}{x.get('osm_id')}"


def _bbox(x: dict) -> list[float] | None:
    b = x.get("boundingbox")  # [sur, norte, oeste, este] como texto
    try:
        s, n, w, e = (float(v) for v in b)
    except (TypeError, ValueError):
        return None
    return [w, s, e, n]


def _candidato(x: dict) -> dict[str, Any]:
    geom = (x.get("geojson") or {}).get("type")
    direccion = x.get("address") or {}
    return {
        "ref": _ref(x),
        "nombre": x.get("display_name"),
        "que_es": f"{x.get('category')}/{x.get('type')}",
        "nivel": x.get("addresstype"),
        "pais": direccion.get("country"),
        "codigo_pais": direccion.get("country_code"),
        "tiene_limite": geom in ("Polygon", "MultiPolygon"),
        # el tamaño distingue un municipio o una localidad de un barrio o de una agrupación parcial.
        # APROXIMADA: sale del límite simplificado de la búsqueda (UMBRAL_BUSQUEDA). Llamada `area_km2`,
        # el agente la daba como el área del lugar (F0, verdades: Chía 85,42 km², son 80,03).
        **({"area_km2_aprox": _area_km2(x["geojson"])} if geom in ("Polygon", "MultiPolygon") else {}),
        "centro": [round(float(x["lon"]), 6), round(float(x["lat"]), 6)] if x.get("lon") else None,
        "bbox": _bbox(x),
        # 2026-12-13: el aviso de lugares_limite llegaba DESPUÉS de elegir y 2 de 5 veces el agente
        # respondía igual con la UPZ (159) lo pedido en la localidad (949). El hecho va donde se elige.
        **({"parte_de": d} if (d := _division_que_lo_contiene(x)) else {}),
    }


def _area_km2(geom: dict) -> float | None:
    try:
        from pyproj import Geod
        from shapely.geometry import shape

        g = shape(geom)
        area, _ = Geod(ellps="WGS84").geometry_area_perimeter(g)
        return round(abs(area) / 1e6, 2)
    except Exception:  # noqa: BLE001 — el área es un hecho de cortesía; sin ella el límite sirve igual
        return None


# --- herramientas --------------------------------------------------------------------------------

@mcp.tool(
    description="Busca un lugar por su NOMBRE (municipio, ciudad, barrio, localidad, vereda) y "
                "devuelve los candidatos con sus hechos: qué es, nivel administrativo, país, si tiene límite "
                "(polígono), su área, centro y extensión. Un nombre suele ser ambiguo (hay varios «Chía»): elige el "
                "candidato por sus hechos y pide su límite con `lugares_limite(ref)`. Para una división "
                "administrativa nómbrala con su tipo y su ciudad («Localidad Teusaquillo, Bogotá», «Comuna 14, "
                "Medellín»): solo «Teusaquillo» devuelve una UPZ y una agrupación parcial, no la localidad. "
                "`codigo_pais` (ISO, p. ej. «co») acota la búsqueda a un país. Fuente: OpenStreetMap (Nominatim), "
                "cartografía colaborativa, no de una entidad oficial; con una dirección (vía y número) suele dar el eje "
                "de la vía, no la placa: para una dirección, `lugares_direccion`.",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    meta=geo_meta(inputs={}, outputs=[], cost="low"),
    structured_output=True,
)
def lugares_buscar(nombre: str, codigo_pais: str | None = None, limite: int = 5) -> dict[str, Any]:
    def buscar() -> dict:
        texto = (nombre or "").strip()
        if not texto or len(texto) > 200:
            return {"error": "falta el nombre del lugar (máximo 200 caracteres)"}
        params: dict[str, Any] = {"q": texto, "format": "jsonv2", "limit": max(1, min(int(limite), MAX_CANDIDATOS)),
                                  "polygon_geojson": 1, "polygon_threshold": UMBRAL_BUSQUEDA, "addressdetails": 1,
                                  "accept-language": "es"}
        if codigo_pais:
            if not re.fullmatch(r"[A-Za-z]{2}(,[A-Za-z]{2})*", codigo_pais):
                return {"error": "codigo_pais debe ser ISO de 2 letras (p. ej. «co»)"}
            params["countrycodes"] = codigo_pais.lower()
        try:
            datos = _pedir("/search", params)
        except ErrorLugares as exc:
            return {"error": str(exc)}
        candidatos = [_candidato(x) for x in datos if isinstance(x, dict)]
        candidatos += _divisiones_que_faltan(candidatos, params)
        nota = ("el área de los candidatos es APROXIMADA (límite simplificado, puede desviarse un 10 %): "
                "sirve para distinguirlos; el área del lugar la da lugares_limite"
                if candidatos else "ningún lugar con ese nombre")
        return geo_result([], facts={"buscado": texto, "fuente": FUENTE, "licencia": LICENCIA,
                                     "candidatos": candidatos, "nota": nota})

    return runner.run(buscar)


def _divisiones_que_faltan(candidatos: list[dict[str, Any]], params: dict[str, Any]) -> list[dict[str, Any]]:
    """La división homónima que CONTIENE a un candidato (`parte_de`) y no salió en la búsqueda, como un
    candidato más (`contiene_a`). Medido 2026-12-13: «Chapinero, Bogotá» solo trae la UPZ; el agente sabía
    que era una parte, pero sin la localidad entre los candidatos contaba en la UPZ (2/8). Es un hecho más:
    elige el agente. Si la búsqueda extra falla, se sigue sin ella."""
    ya = {_sin_tildes(str(c["nombre"] or "").split(",")[0]) for c in candidatos} | {c["ref"] for c in candidatos}
    extra: list[dict[str, Any]] = []
    for c in candidatos[:MAX_CANDIDATOS]:
        division = c.get("parte_de")
        if not division or _sin_tildes(division) in ya or not c.get("centro") or len(extra) >= 2:
            continue
        ya.add(_sin_tildes(division))
        try:
            datos = _pedir("/search", {**params, "q": division, "limit": 3})
        except ErrorLugares:
            continue
        lon, lat = c["centro"]
        for x in datos if isinstance(datos, list) else []:
            nuevo = _candidato(x) if isinstance(x, dict) else None
            b = nuevo and nuevo["bbox"]
            if (nuevo and b and nuevo["ref"] not in ya and nuevo["tiene_limite"]
                    and _sin_tildes(str(nuevo["nombre"])).startswith(_sin_tildes(division))
                    and b[0] <= lon <= b[2] and b[1] <= lat <= b[3]):
                extra.append({**nuevo, "contiene_a": c["ref"]})
                ya.add(nuevo["ref"])
                break
    return extra


def _sin_tildes(texto: str) -> str:
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")


def _division_que_lo_contiene(x: dict) -> str | None:
    """La división que CONTIENE al lugar y cuyo nombre está dentro del suyo: «UPZs Localidad Chapinero»
    está en «Localidad Chapinero». F3: el agente usaba ese límite y lo llamaba «la localidad»."""
    partes = [p.strip() for p in str(x.get("display_name") or "").split(",")]
    if len(partes) < 2:
        return None
    propio = _sin_tildes(partes[0])
    # 2026-12-13: «UPZ Chapinero» está en «Localidad Chapinero» con el MISMO nombre y otro tipo de división;
    # sin el aviso el agente contaba en la UPZ (159 lotes) lo pedido en la localidad (949).
    return next((p for p in partes[1:] if _sin_tildes(p) != propio
                 and (_sin_tildes(p) in propio or (_nombre_sin_tipo(p) and _nombre_sin_tipo(p) == _nombre_sin_tipo(propio)))),
                None)


_TIPOS_DIVISION = re.compile(r"^(upzs?|upl|localidad|comuna|barrio|vereda|corregimiento|sector|zona)\s+")


def _nombre_sin_tipo(texto: str) -> str:
    """«UPZ Chapinero» y «Localidad Chapinero» → «chapinero». Un nombre SIN tipo («Chapinero») no cuenta:
    no se sabe qué división es."""
    t = _sin_tildes(texto).strip()
    sin = _TIPOS_DIVISION.sub("", t)
    return sin if sin != t else ""


@mcp.tool(
    description="El límite (polígono) de un lugar elegido de `lugares_buscar`, por su `ref` (p. ej. «R10687625»), "
                "como capa en EPSG:4326, con su área. Con esa capa otras herramientas operan sobre el lugar "
                "(NDVI, recortes, conteos). Si el lugar es solo un punto, devuelve el punto y lo dice. Fuente: "
                "OpenStreetMap (Nominatim), cartografía colaborativa, no de una entidad oficial. El límite "
                "oficial de un municipio o departamento de Colombia es el Marco Geoestadístico Nacional (MGN) "
                "del DANE, que puede estar entre los servicios conectados (búscalo con find_tools).",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    meta=geo_meta(inputs={}, outputs=["feature_collection"], cost="low"),
    structured_output=True,
)
def lugares_limite(ref: str) -> dict[str, Any]:
    def limite() -> dict:
        m = re.fullmatch(r"([NWR])(\d{1,12})", (ref or "").strip().upper())
        if not m:
            return {"error": "ref no válida: usa la de un candidato de lugares_buscar (p. ej. «R10687625»)"}
        try:
            datos = _pedir("/lookup", {"osm_ids": m.group(0), "format": "jsonv2", "polygon_geojson": 1,
                                       "polygon_threshold": SIMPLIFICACION, "addressdetails": 1,
                                       "accept-language": "es"})
        except ErrorLugares as exc:
            return {"error": str(exc)}
        x = next((d for d in datos or [] if isinstance(d, dict) and d.get("geojson")), None)
        if x is None:
            return {"error": f"no se encontró el lugar {m.group(0)}"}
        geom = x["geojson"]
        es_area = geom.get("type") in ("Polygon", "MultiPolygon")
        nombre = str(x.get("name") or x.get("display_name") or m.group(0))
        props = {"nombre": nombre, "nombre_completo": x.get("display_name"), "nivel": x.get("addresstype"),
                 "ref": m.group(0)}
        fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": geom, "properties": props}]}
        hechos: dict[str, Any] = {}
        division = _division_que_lo_contiene(x)
        if division:  # PRIMERO: el resultado llega recortado a quien juzga la respuesta
            hechos["aviso"] = (f"este límite es «{nombre}», una PARTE de «{division}» (que la contiene), no "
                               f"«{division}»: no lo nombres «{division}». Si se pidió «{division}», búscala "
                               "con lugares_buscar por ese nombre (y su ciudad) y usa SU límite")
        # la fuente va justo tras el aviso (si lo hay) y delante de los demás hechos: el resultado llega
        # recortado a quien juzga
        hechos.update({"fuente": FUENTE, "licencia": LICENCIA,
                       "lugar": x.get("display_name"), "nivel": x.get("addresstype"),
                       "geometria": geom.get("type"), "bbox": _bbox(x)})
        if es_area:
            hechos["area_km2"] = _area_km2(geom)
        else:
            hechos["nota"] = "este lugar es un punto (sin límite): para un área usa otro candidato o un radio"
        # un límite es un área de interés: se dibuja como contorno, para no tapar lo que se calcule dentro
        return geo_result([feature_collection(nombre if es_area else f"{nombre} (punto)", fc, crs="EPSG:4326")],
                          facts=hechos, style_hint={"solo_contorno": True} if es_area else None)

    return runner.run(limite)


@mcp.tool(
    description="Geocodifica una DIRECCIÓN (vía y número, p. ej. «Calle 35 # 6-29, Bogotá») y devuelve sus "
                "candidatos como puntos en EPSG:4326, cada uno con la dirección normalizada, `lon`/`lat`, el "
                "puntaje de coincidencia (0-100) y el tipo de coincidencia con lo que significa: la placa "
                "(`PointAddress`), una posición interpolada sobre la calle (`StreetAddress`), o solo la vía o la "
                "ciudad (`StreetName`, `Locality`), que no son la dirección pedida. El `lon`/`lat` de un candidato "
                "es el punto para las herramientas que reciben un punto. `codigo_pais` (ISO de 2 o 3 letras) "
                "acota el país. Para un lugar con nombre (municipio, barrio) y su límite, `lugares_buscar`. Cada "
                "respuesta dice su fuente (por defecto el geocodificador mundial de Esri, no una entidad oficial) "
                "y sus términos de uso.",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    meta=geo_meta(inputs={}, outputs=["feature_collection"], cost="low"),
    structured_output=True,
)
def lugares_direccion(direccion: str, codigo_pais: str | None = None, limite: int = 3) -> dict[str, Any]:
    return runner.run(lambda: _geocodificar_direccion(direccion, codigo_pais, limite))


def _geocodificar_direccion(direccion: str, codigo_pais: str | None, limite: int) -> dict[str, Any]:
    texto = (direccion or "").strip()
    if not texto or len(texto) > 200:
        return {"error": "falta la dirección (máximo 200 caracteres)"}
    try:
        prov = direcciones.proveedor()
    except ValueError as exc:
        return {"error": str(exc)}
    if not direcciones.pais_valido(codigo_pais, prov):
        return {"error": "codigo_pais debe ser ISO de 2 letras (p. ej. «co»)" + (" o de 3 («COL»)"
                                                                                  if prov == "esri" else "")}
    n = max(1, min(int(limite), MAX_CANDIDATOS))
    try:
        if prov == "esri":
            datos = _pedir("/findAddressCandidates", direcciones.peticion_esri(texto, codigo_pais, n),
                           base=direcciones.ESRI_URL)
            candidatos = direcciones.candidatos_esri(datos)
        else:
            candidatos = direcciones.candidatos_nominatim(
                _pedir("/search", direcciones.peticion_nominatim(texto, codigo_pais, n)))
    except (ErrorLugares, ValueError) as exc:
        return {"error": str(exc)}
    origen = direcciones.procedencia(prov)
    hechos: dict[str, Any] = {"buscado": texto, "proveedor": prov, **origen, "candidatos": candidatos[:n]}
    if not candidatos:
        hechos["nota"] = "ninguna dirección encontrada"
        return geo_result([], facts=hechos)
    if (empate := direcciones.aviso_de_empate(candidatos[:n])) is not None:
        hechos = {"aviso": empate, **hechos}  # PRIMERO: el resultado llega recortado a quien lo juzga
    hechos["nota"] = ("`lon`/`lat` de un candidato es el punto (EPSG:4326) para las herramientas que reciben un "
                      "punto; `tipo_coincidencia` y `significado` dicen si es la placa o solo la vía o la ciudad")
    fc = direcciones.capa_de_puntos(candidatos[:n], origen["fuente"])
    nombre = str(candidatos[0]["direccion"] or texto)
    return geo_result([feature_collection(nombre, fc, crs="EPSG:4326")], facts=hechos)


def build_app():
    keys = KeyRing.from_json(os.environ.get("LUGARES_MCP_KEYS", "[]"), known_scopes={"lugares:read"},
                             tool_scopes=SCOPES)
    if not len(keys):
        raise RuntimeError("lugares-mcp no arranca sin claves (LUGARES_MCP_KEYS)")
    return GeoMcpAuth(herramientas_en_hilo(mcp).streamable_http_app(), keys, RateLimiter(), service="lugares-mcp")


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("LUGARES_MCP_PORT", "9700")))
