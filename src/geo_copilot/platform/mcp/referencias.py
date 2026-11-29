"""Las REFERENCIAS geo de las herramientas MCP: el LLM pasa `activa`, `ds_…`, una capa del mapa,
`seleccion`, `viewport`, `dibujo` o `punto`, y el núcleo pone la geometría (nunca la inventa el
LLM). También los topes de lo que viaja (a un servicio y de vuelta al LLM).

Salió de `hub.py` (F4 del plan de calidad: 1.097 líneas), tal cual.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

from geo_copilot.core.logging import get_logger

if TYPE_CHECKING:
    from geo_copilot.platform.mcp.hub import EstadoTool

logger = get_logger(__name__)

_MAX_OBS = 3000  # caracteres de salida externa que ve el LLM por llamada (MCP_OBS_MAX_CHARS)
_MAX_GEO_ENTRADA = 5000  # elementos de una capa enviada a un servicio (MCP_GEO_MAX_FEATURES)

#: Qué va primero en un resultado, para el LLM y para el juez (los dos recortan por el final): lo que quedó
#: en el mapa antes que los hechos (el juez no veía «capas»); estado, avisos y errores antes que `datos`.
ORDEN_DEL_RESULTADO = ("estado", "capas", "capa_raster", "no_se_pudo_pintar", "mapa", "avisos", "errores",
                       "datos", "hechos", "facts", "message", "error")


def en_orden_del_resultado(campos: dict) -> dict:
    """Los mismos campos, con los de `ORDEN_DEL_RESULTADO` (si vienen) delante y en ese orden."""
    return {**{k: campos[k] for k in ORDEN_DEL_RESULTADO if k in campos}, **campos}


def _max_obs() -> int:
    from geo_copilot.core.config import get_settings

    v = getattr(get_settings(), "mcp_obs_max_chars", _MAX_OBS)
    return v if isinstance(v, int) and v > 0 else _MAX_OBS


def _max_geo() -> int:
    from geo_copilot.core.config import get_settings

    v = getattr(get_settings(), "mcp_geo_max_features", _MAX_GEO_ENTRADA)
    return v if isinstance(v, int) and v > 0 else _MAX_GEO_ENTRADA


class _CapaDemasiadoGrande(Exception):
    def __init__(self, n: int, maximo: int, bbox: Any = None) -> None:
        super().__init__(f"{n}>{maximo}")
        self.n, self.maximo, self.bbox = n, maximo, bbox


#: Navegador 2026-11-03 (Terrnova): con un lugar NOMBRADO («áreas protegidas en Chía») y el mapa vacío,
#: las referencias listadas eran todas del mapa, y la única que podía dar un polígono era `dibujo`: el
#: agente le pedía al usuario dibujarlo. El nombre ya es el DÓNDE; lo que falta es convertirlo en capa.
LUGAR_NOMBRADO = (
    "Un lugar que el usuario NOMBRÓ (dirección, barrio, municipio) no se le pide en el mapa: tráelo tú "
    "como capa con una herramienta que lo busque por su nombre (su límite si se pide un área) y pasa esa capa."
)

#: Las referencias que nombran algo DEL MAPA: si no resuelven, lo que falta está en el mapa (p. ej. `punto`
#: sin punto marcado), y el hecho del lugar nombrado no aplica.
_REFS_DEL_MAPA = frozenset({"activa", "seleccion", "viewport", "dibujo", "punto"})

_REFERENCIA_GEO = {
    "type": "string",
    "description": (
        "Referencia a una capa, NO geometría escrita a mano: `activa` (la capa de trabajo "
        "actual, p. ej. lo que acabas de consultar), el id `ds_…` de un dataset del "
        "workspace, el [id] (o el nombre exacto) de una capa de 'CAPAS EN EL MAPA', `seleccion` (solo lo "
        "SELECCIONADO en el mapa), `viewport` (la zona visible del mapa), `dibujo` (lo último que "
        "DIBUJÓ el usuario) o `punto` (el PUNTO MARCADO por el usuario: su «aquí»). " + LUGAR_NOMBRADO
    ),
}


def _admite_geometria(prop: Any) -> bool:
    """¿El tipo del servidor puede llevar una geometría? (un número nunca lo es)."""
    if not isinstance(prop, dict):
        return False
    tipos = {prop.get("type")} | {p.get("type") for p in prop.get("anyOf") or [] if isinstance(p, dict)}
    return bool(tipos & {"object", "array", "string", None}) and not tipos <= {"number", "integer", "null"}


_TIPOS_GEOJSON = ("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon")


def _tipos_de_geometria(prop: Any) -> list[str] | None:
    """Los tipos GeoJSON que pide un argumento cuyo ESQUEMA es una geometría, o None si no lo es.

    Un objeto con `type` y `coordinates` es una geometría GeoJSON por definición del estándar,
    lo diga o no el servidor en `_meta.geo`.
    """
    if not isinstance(prop, dict) or prop.get("type") not in ("object", None):
        return None
    props = prop.get("properties") or {}
    if not isinstance(props, dict) or "coordinates" not in props or "type" not in props:
        return None
    t = props.get("type") or {}
    pedidos = [t["const"]] if "const" in t else list(t.get("enum") or [])
    tipos = [x for x in pedidos if x in _TIPOS_GEOJSON]
    return tipos or list(_TIPOS_GEOJSON)


def _variante_arreglo(prop: Any) -> dict | None:
    """El esquema de arreglo de un argumento, también si es opcional (`type: [array, null]` o
    `anyOf: [{array}, {null}]`, la forma usual de Pydantic/FastMCP); None si no es un arreglo."""
    if not isinstance(prop, dict):
        return None
    tipo = prop.get("type")
    if tipo == "array" or (isinstance(tipo, list) and "array" in tipo and set(tipo) <= {"array", "null"}):
        return prop
    variantes = [p for p in prop.get("anyOf") or [] if isinstance(p, dict)]
    arreglos = [p for p in variantes if p.get("type") == "array"]
    if len(arreglos) == 1 and all(p.get("type") in ("array", "null") for p in variantes):
        return arreglos[0]
    return None


def _es_bbox(nombre: str, prop: Any) -> bool:
    """¿Es un `bbox` de GeoJSON (RFC 7946 §5: [oeste, sur, este, norte])? Por su nombre estándar y su forma.

    Un arreglo de números llamado `bbox` en el que caben 4: esa es la definición del miembro `bbox`.
    """
    arreglo = _variante_arreglo(prop) if nombre.casefold() == "bbox" else None
    if arreglo is None:
        return False
    items = arreglo.get("items") or {}
    if not isinstance(items, dict) or items.get("type") not in ("number", "integer", None):
        return False
    return int(arreglo.get("minItems") or 0) <= 4 <= int(arreglo.get("maxItems") or 4)


def solo_rectangulo(spec: Any) -> bool:
    """¿El argumento recibe solo el RECTÁNGULO de la capa (un bbox), no su forma?"""
    acepta = set((spec or {}).get("accepts") or []) if isinstance(spec, dict) else set()
    return "bbox" in acepta and not acepta & {"geometry", "geojson_geometry"}


def geo_inferido(esquema: Any) -> dict:
    """`_meta.geo` deducido del esquema cuando el servidor no lo declara.

    Navegador 2026-11-02: un servicio remoto pedía `poligono` (GeoJSON) sin `_meta.geo` y el LLM
    escribía el polígono a mano: un punto repetido 4 veces o un rectángulo a ojo; «áreas protegidas
    a 5 km» dio 0 donde había 2. Con esto el LLM pasa una referencia y el núcleo pone la geometría.
    """
    props = (esquema or {}).get("properties") if isinstance(esquema, dict) else None
    entradas: dict[str, dict] = {}
    for nombre, prop in (props or {}).items():
        if (tipos := _tipos_de_geometria(prop)) is not None:
            entradas[nombre] = {"accepts": ["geojson_geometry"], "types": tipos}
        elif _es_bbox(nombre, prop):
            # Navegador 2026-11-03: «X a menos de N km de Y» contra un servicio que pide `bbox`
            # (sin `_meta.geo`): el LLM escribía el rectángulo a mano (el del municipio entero, uno
            # mínimo alrededor del punto) y N se perdía. Ahora pasa la capa del buffer y el núcleo
            # pone su rectángulo.
            entradas[nombre] = {"accepts": ["bbox"]}
    return {"inputs": entradas} if entradas else {}


def _una_geometria(fc: dict, tipos: list[str]) -> tuple[dict | None, str | None]:
    """La capa como UNA geometría GeoJSON de los tipos que acepta el servicio (o el motivo de no)."""
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    geoms = [shape(f["geometry"]) for f in fc.get("features", []) if f.get("geometry")]
    if not geoms:
        return None, "no tiene geometrías"
    unida = unary_union([g if g.is_valid else g.buffer(0) for g in geoms])
    if unida.geom_type in tipos:
        return dict(mapping(unida)), None
    simple = {"MultiPolygon": "Polygon", "MultiLineString": "LineString", "MultiPoint": "Point"}
    multi = {v: k for k, v in simple.items()}
    if multi.get(unida.geom_type) in tipos:
        return {"type": multi[unida.geom_type], "coordinates": [mapping(unida)["coordinates"]]}, None
    if simple.get(unida.geom_type) in tipos and len(getattr(unida, "geoms", [])) > 1:
        return None, (f"es un {unida.geom_type} de {len(unida.geoms)} partes separadas y el servicio solo "
                      f"acepta {', '.join(tipos)}: pásale una parte (`seleccion`) o di al usuario que no se puede de una vez")
    if "Point" in unida.geom_type and any("Polygon" in t for t in tipos):
        # Una dirección geocodificada es un punto: el servicio pide un área (navegador 2026-11-03)
        return None, (f"es {unida.geom_type}, sin área, y el servicio solo acepta {', '.join(tipos)}: pásale el "
                      "límite del lugar o una zona alrededor del punto (`ws_buffer` de esa capa)")
    return None, f"es {unida.geom_type} y el servicio solo acepta {', '.join(tipos)}"


def _esquema_con_referencias(esquema: dict, geo_in: dict) -> dict:
    """El esquema que ve el LLM: los argumentos geo se piden como referencia (V5 F3: con `aoi: object` el
    LLM inventaba la geometría; la pone `_resolver_geo`). Lo que el servidor dice de ellos (topes, «va con
    `ancho_m`») va detrás, como lo que recibe el servicio: reemplazarlo le ocultaba al LLM los topes y el ancho TOTAL."""
    if not geo_in:
        return esquema
    props = dict(esquema.get("properties") or {})
    for nombre, spec in geo_in.items():
        if nombre in props and _admite_geometria(props[nombre]):
            servidor = str(props[nombre].get("description") or "").strip()
            props[nombre] = {**_REFERENCIA_GEO, "description": _REFERENCIA_GEO["description"]
                             + (f" Lo que recibe el servicio (el núcleo lo arma desde la capa): {servidor}" if servidor else "")}
            if solo_rectangulo(spec):
                props[nombre]["description"] += _SOLO_RECTANGULO
    return {**esquema, "properties": props}


_SOLO_RECTANGULO = (
    " Este argumento recibe solo el RECTÁNGULO que envuelve la capa (o los cuatro números "
    "oeste,sur,este,norte si el usuario los dio), no su forma: para una zona a N km/m de algo, pasa la "
    "capa de su buffer (`ws_buffer`); lo que el servicio devuelva en las esquinas del rectángulo puede "
    "quedar a más de esa distancia, así que no lo presentes como «a menos de N» sin comprobarlo contra "
    "el buffer. El rectángulo de un `punto` no tiene área: no sirve como zona alrededor de él."
)


def _limitar(texto: str) -> str:
    maximo = _max_obs()
    if len(texto) <= maximo:
        return texto
    return (texto[:maximo] + f"…(RECORTADO: ves {maximo} de {len(texto)} caracteres; el resto NO lo has "
            "visto — no afirmes nada sobre él)")


#: De cada entrada de `procedencia` (contrato rt/1) lo que el LLM necesita para citar y fechar el
#: dato: de quién es, la cita, la licencia, cuándo se consultó y si vino completo. La consulta a la
#: fuente, la caché, la huella o las transformaciones son detalle técnico: quedan en los hechos
#: estructurados (`ToolOutcome.facts`, si la respuesta trae capa) para la UI, no en la observación.
#: Acoplado a la forma de rt/1: un campo que el contrato añada a la entrada NO llega al LLM hasta
#: sumarlo aquí (la `atribucion` va dentro de `cita`; los avisos de calidad, en `avisos` arriba).
_PROCEDENCIA_PARA_EL_LLM = ("fuente_id", "entidad", "acto", "cita", "licencia", "servido_desde",
                            "consultado_en", "datos_actualizados_en", "version_dataset", "completitud")


def procedencia_breve(hechos: Any) -> Any:
    """Los hechos con su `procedencia` reducida a lo esencial para el LLM (el resto, igual).

    Navegador 2026-11-03: la procedencia de Terrnova (~3,6k caracteres: la consulta SoQL, la caché,
    la huella…) entraba entera en la observación, se comía el tope y desplazaba los datos útiles.
    """
    if not (isinstance(hechos, dict) and hechos.get("contrato") == "rt/1"
            and isinstance(hechos.get("procedencia"), list)):
        return hechos  # otro servidor: su procedencia no tiene esta forma, va tal cual
    breve = []
    for p in hechos["procedencia"]:
        if not isinstance(p, dict):
            breve.append(p)
            continue
        e = {k: p[k] for k in _PROCEDENCIA_PARA_EL_LLM if p.get(k) not in (None, "", [], {})}
        if isinstance(e.get("licencia"), dict):  # su URL no aporta: el SPDX la identifica
            e["licencia"] = {k: v for k, v in e["licencia"].items() if k != "url" and v is not None}
        breve.append(e)
    return {**hechos, "procedencia": breve}


def _id_por_nombre(valor: str, working: dict) -> str:
    """El [id] de la capa del mapa que se llama EXACTAMENTE así (sin distinguir mayúsculas).

    El LLM nombra la capa como la nombra el usuario («Área 1», V4 FH.3): un nombre que
    identifica una sola capa es una referencia tan inequívoca como su id. Si hay
    dos capas con ese nombre, no se elige: sigue siendo un valor sin resolver.
    """
    v = valor.strip().strip("[]").strip()
    capas = (working.get("map_context") or {}).get("layers") or []
    if any(c.get("id") == v for c in capas):
        return v
    iguales = [c.get("id") for c in capas if str(c.get("name") or "").strip().casefold() == v.casefold()]
    return str(iguales[0]) if len(iguales) == 1 and iguales[0] else v


def _area_del_mapa(valor: str, working: dict) -> dict[str, Any] | None:
    """`punto` (el punto marcado) o `viewport` (la zona visible) como FeatureCollection."""
    if valor == "punto":
        pt = (working.get("map_context") or {}).get("clicked_point") or {}
        if pt.get("lon") is None or pt.get("lat") is None:
            return None
        return {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
                "geometry": {"type": "Point", "coordinates": [pt["lon"], pt["lat"]]}}]}
    bbox = (((working.get("map_context") or {}).get("viewport") or {}).get("bbox"))
    if not (bbox and len(bbox) == 4):
        return None
    x0, y0, x1, y1 = bbox
    return {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
            "geometry": {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1],
                                                              [x0, y1], [x0, y0]]]}}]}


async def _seleccion(working: dict) -> tuple[dict[str, Any] | None, str | None]:
    """FH.2: lo seleccionado en el mapa (o por el agente en este turno): (en memoria, o su dataset)."""
    from geo_copilot.platform.seleccion import filtrar, seleccion_actual
    from geo_copilot.platform.workspace.context import store_actual

    sel = seleccion_actual(working)
    if sel is None:
        return None, None
    datos = ((working.get("map_layers") or {}).get(sel.layer_id) or {}).get("data")
    if isinstance(datos, dict):
        sub = filtrar(datos, sel)
        return (sub if sub["features"] else None), None
    store = store_actual()
    if store is None or not working.get("session_id"):
        return None, None
    from geo_copilot.platform.seleccion import dataset_de_seleccion

    return None, await dataset_de_seleccion(store, working["session_id"], sel, working)


async def _desde_workspace(ds_id: str | None, working: dict) -> dict[str, Any] | None:
    """Un dataset del workspace (FH.5: su subconjunto si está filtrado), sin cortar en silencio."""
    from geo_copilot.platform.workspace.context import store_actual

    store = store_actual()
    if not ds_id or store is None or not working.get("session_id"):
        return None
    try:
        from geo_copilot.platform.seleccion import dataset_efectivo

        # FH.5: una capa filtrada es su subconjunto también para los servicios conectados
        ds_id = await dataset_efectivo(store, working["session_id"], ds_id, working)
        maximo = _max_geo()
        fc = await store.to_geojson(working["session_id"], ds_id, limit=maximo + 1)
    except Exception:  # noqa: BLE001 — id inexistente o ajeno: el llamador lo informa
        return None
    if len(fc.get("features") or []) > maximo:
        # Antes se cortaba en silencio a 5000: un NDVI por lote de 20.000 lotes se calculaba
        # sobre la cuarta parte y se narraba como el total.
        try:
            ref = await store.get(working["session_id"], ds_id)
        except Exception:  # noqa: BLE001 — sin la extensión, un bbox tampoco se puede dar
            ref = None
        raise _CapaDemasiadoGrande(len(fc["features"]), maximo, getattr(ref, "bbox", None))
    return fc


async def _geojson_de_referencia(valor: str, working: dict) -> dict[str, Any] | None:
    """La FeatureCollection a la que apunta una referencia de capa, o None.

    `activa` (la misma regla de capa en foco que simbología y python_agent, S1.4),
    `viewport` (la zona visible), `punto` (el punto marcado), el [id] de una capa del mapa o un `ds_…` del
    workspace — incluidas las capas demasiado grandes para ir inline.
    """
    ds_id: str | None = None
    if valor == "dibujo":
        from geo_copilot.orchestrator.layer_resolution import capa_del_ultimo_dibujo

        valor = capa_del_ultimo_dibujo(working) or valor
    if valor == "activa":
        from geo_copilot.orchestrator.layer_resolution import resolver_capa

        foco = resolver_capa({**working, "target_layer_id": None}, con_features=True)
        if foco is not None:
            return foco.geojson
        ds_id = (working.get("result_layer_ref") or {}).get("id")
    elif valor == "seleccion":
        en_memoria, ds_id = await _seleccion(working)
        if en_memoria is not None or ds_id is None:
            return en_memoria
    elif valor in ("punto", "viewport"):
        return _area_del_mapa(valor, working)
    else:
        valor = _id_por_nombre(valor, working)
        capa = (working.get("map_layers") or {}).get(valor) or {}
        if isinstance(capa.get("data"), dict) and capa["data"]:
            return cast(dict[str, Any], capa["data"])
        if (extension := _extension_de_raster(valor, working)) is not None:
            return extension
        ds_id = valor if valor.startswith("ds_") else next(
            (lyr.get("dataset_id") for lyr in ((working.get("map_context") or {}).get("layers") or [])
             if lyr.get("id") == valor and lyr.get("dataset_id")), None)
    return await _desde_workspace(ds_id, working)


def _extension_de_raster(valor: str, working: dict) -> dict[str, Any] | None:
    """Una capa raster del mapa como zona: su extensión. «¿Cómo está la vegetación ahí?» señala la
    imagen que el usuario acaba de ver; antes se rechazaba (solo valían capas vectoriales)."""
    lyr = next((x for x in ((working.get("map_context") or {}).get("layers") or []) if x.get("id") == valor), None)
    b = (lyr or {}).get("bbox")
    if not lyr or str(lyr.get("kind") or "").startswith("vector") or not (isinstance(b, list) and len(b) == 4):
        return None
    w, s_, e, n = (float(v) for v in b)
    return {"type": "FeatureCollection", "features": [{
        "type": "Feature", "properties": {"capa": lyr.get("name")},
        "geometry": {"type": "Polygon", "coordinates": [[[w, s_], [e, s_], [e, n], [w, n], [w, s_]]]}}]}


def _referencias_validas(working: dict) -> str:
    """Las referencias geo que HOY resuelven en esta sesión: el hecho que el agente
    necesita tras un rechazo (V5 F4: escribió el punto a mano, se le rechazó sin
    decirle que existía `punto`, y concluyó que «un punto no se puede medir»)."""
    mc = working.get("map_context") or {}
    refs = ["`activa`"]
    from geo_copilot.platform.seleccion import seleccion_actual

    if (sel := seleccion_actual(working)) is not None:
        refs.append(f"`seleccion` ({sel.count if sel.count is not None else len(sel.ids or ())} de «{sel.layer_name}»)")
    if (mc.get("viewport") or {}).get("bbox"):
        refs.append("`viewport`")
    from geo_copilot.orchestrator.layer_resolution import capa_del_ultimo_dibujo

    if (dib := capa_del_ultimo_dibujo(working)) is not None:
        refs.append(f"`dibujo` ([{dib}], lo último que dibujó el usuario)")
    pt = mc.get("clicked_point") or {}
    if pt.get("lon") is not None and pt.get("lat") is not None:
        refs.append(f"`punto` (marcado en lon {pt['lon']:.5f}, lat {pt['lat']:.5f})")
    capas = [f"`{lyr['id']}` ({lyr.get('name', '')})" for lyr in (mc.get("layers") or [])
             if lyr.get("id") and str(lyr.get("kind") or "vector").startswith("vector")]
    capas += [f"`{lyr['id']}` (la extensión de la imagen «{lyr.get('name', '')}»)" for lyr in (mc.get("layers") or [])
              if lyr.get("id") and not str(lyr.get("kind") or "vector").startswith("vector") and lyr.get("bbox")]
    refs += capas[:8]
    return ", ".join(refs) + ". No escribas geometría a mano."


_NUMERO = r"\s*(-?\d+(?:\.\d+)?)\s*"
_BBOX_TEXTO = re.compile(r"\[?" + ",".join([_NUMERO] * 4) + r"\]?")


def _bbox_escrito(valor: str) -> list[float] | None:
    """[minx, miny, maxx, maxy] si el texto son exactamente cuatro números en orden válido; si no, None."""
    m = _BBOX_TEXTO.fullmatch(valor.strip())
    if not m:
        return None
    x1, y1, x2, y2 = (float(v) for v in m.groups())
    if -180 <= x1 < x2 <= 180 and -90 <= y1 < y2 <= 90:
        return [x1, y1, x2, y2]
    return None


_REF_LUGAR = re.compile(r"[NWR]\d{1,12}")


def _pista_de_lugar(valor: str) -> str:
    """Si es la ref de un candidato de lugares (OSM), qué hacer con ella.

    V5 (capas globales): el agente buscó «Chía» con lugares_buscar y pasó su ref («R10687625») como zona;
    el rechazo genérico lo hizo rendirse en 4 de 6 preguntas. La ref es de un LUGAR, no una capa: su límite
    entra a la sesión con lugares_limite y esa capa sí es una zona.
    """
    if not _REF_LUGAR.fullmatch(valor.strip().upper()):
        return ""
    return (f"`{valor}` es la referencia de un LUGAR (de lugares_buscar), no una capa. Hazlo tú ahora, sin "
            f"pedírselo al usuario: llama lugares_limite(ref=\"{valor}\") y vuelve a llamar esta herramienta con "
            "la capa que deja (su id `ds_…` o su nombre). ")


def _pista_de_nombre(valor: str) -> str:
    """El hecho del lugar nombrado, salvo que el valor sea una referencia del mapa o del workspace."""
    v = valor.strip()
    return "" if v in _REFS_DEL_MAPA or v.startswith("ds_") else LUGAR_NOMBRADO + " "


def _valor_de_capa(fc: dict, acepta: set, spec: Any) -> tuple[Any, str | None]:
    """Lo que recibe el servicio por una capa: una geometría, la capa entera o su bbox."""
    if "geojson_geometry" in acepta:
        return _una_geometria(fc, list((spec or {}).get("types") or _TIPOS_GEOJSON))
    if "geometry" in acepta:
        return fc, None
    if "bbox" in acepta:
        from shapely.geometry import shape

        xs = [shape(f["geometry"]).bounds for f in fc.get("features", []) if f.get("geometry")]
        if xs:
            return [min(b[0] for b in xs), min(b[1] for b in xs), max(b[2] for b in xs), max(b[3] for b in xs)], None
    return None, None


async def _resolver_geo(est: EstadoTool, working: dict, args: dict) -> tuple[dict, str | None]:
    """Sustituye referencias de capa por su geometría/bbox en los argumentos geo declarados."""
    entradas = (est.geo.get("inputs") or {}) if est.geo else {}
    salida = dict(args)
    for nombre, spec in entradas.items():
        valor = salida.get(nombre)
        if not isinstance(valor, str):
            continue
        acepta = set((spec or {}).get("accepts") or [])
        if "bbox" in acepta and (numeros := _bbox_escrito(valor)) is not None:
            # V5 (ogc-mcp): el usuario dio el rectángulo en números y el LLM lo pasó como texto
            # «-74.23,4.46,-74.0,4.84»; se trataba como referencia de capa, se rechazaba y se le
            # pedía al usuario dibujarlo. Cuatro números SON un bbox: no hay que inventar nada.
            salida[nombre] = numeros
            continue
        try:
            fc = await _geojson_de_referencia(valor, working)
        except _CapaDemasiadoGrande as exc:
            if "bbox" in acepta and "geometry" not in acepta and exc.bbox:
                # para un bbox no hacen falta los elementos: la extensión de TODO el dataset
                salida[nombre] = list(exc.bbox)
                continue
            else:
                return args, (f"`{valor}` tiene más de {exc.maximo} elementos: el servicio recibiría solo una "
                              "parte y el resultado no sería de toda la capa. No se ejecutó. Acótala "
                              "(`seleccion`, un filtro, `viewport`) o dilo al usuario.")
        if fc is None:
            if acepta & {"geometry", "bbox", "layer_ref", "geojson_geometry"}:
                return args, (f"`{valor}` no es una capa de esta sesión para el argumento `{nombre}`. "
                              f"{_pista_de_lugar(valor) or _pista_de_nombre(valor)}"
                              f"Referencias válidas ahora: {_referencias_validas(working)}")
            continue
        valor_geo, motivo = _valor_de_capa(fc, acepta, spec)
        if motivo:
            return args, f"`{valor}` no sirve para `{nombre}`: {motivo}. No se ejecutó."
        if valor_geo is not None:
            salida[nombre] = valor_geo
    return salida, None
