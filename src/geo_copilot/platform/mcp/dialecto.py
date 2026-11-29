"""El `_meta.geo` de cada servidor, en el formato del núcleo: `{inputs: {arg: spec}, outputs: [...]}`.

Hay dos dialectos:

- el del `geo_mcp_kit` (`{inputs, outputs}`), que es el del núcleo y pasa tal cual;
- el de Terrnova: `{entrada: [{argumentos, tipo, crs, max_vertices, max_lado_grados, ancho,
  requerido}], salida: bool}`.

Por qué (2026-11-28): Terrnova empezó a publicar `_meta.geo` en su dialecto. Como no venía vacío,
`geo_inferido` dejaba de correr, y el núcleo, que lee `inputs`, no encontraba ningún argumento geo:
0 de 485 herramientas tenían la geometría puesta por el núcleo, y el LLM volvía a escribir el
GeoJSON a mano. Se traduce en un solo sitio (al evaluar la herramienta en `hub.py`), así el panel,
`ejecucion.py` y `referencias.py` reciben siempre el formato del núcleo.
"""

from __future__ import annotations

from typing import Any

from geo_copilot.platform.mcp.referencias import _tipos_de_geometria, geo_inferido

#: `tipo` de Terrnova → los tipos GeoJSON que admite. `punto` (lon, lat en dos argumentos) y
#: `divipola` (un código) no son una geometría que el núcleo ponga: los sigue escribiendo el LLM.
_GEOMETRIA_DE = {"poligono": "Polygon", "corredor": "LineString"}

#: Topes y argumento hermano que se copian al spec tal como los declara el servidor (los aplica
#: `topes.py` antes de llamar).
_COPIADOS = ("max_vertices", "max_lado_grados", "ancho")

#: Si `_meta.geo` no trae el tope, el esquema lo puede traer en su extensión `x-terrnova-*`.
_EXTENSION = {"max_vertices": "x-terrnova-max-vertices", "max_lado_grados": "x-terrnova-max-lado-grados"}


def es_dialecto_terrnova(meta: Any) -> bool:
    return isinstance(meta, dict) and ("entrada" in meta or "salida" in meta)


def ficha_de_fuente(meta: Any) -> dict[str, Any]:
    """`{fuente, entradas}` de una tool de Terrnova (su `_meta` entero), o `{}` si no lo es.

    Con eso el núcleo sabe qué herramientas consultan la MISMA fuente con otra entrada (el polígono, el
    rectángulo, el punto): el hecho que necesita el LLM cuando la zona no cabe en una de ellas.
    """
    if not isinstance(meta, dict):
        return {}
    fuente = (meta.get("terranova") or {}).get("fuente") if isinstance(meta.get("terranova"), dict) else None
    geo: dict = meta["geo"] if es_dialecto_terrnova(meta.get("geo")) else {}
    tipos = tuple(e["tipo"] for e in geo.get("entrada") or [] if isinstance(e, dict) and isinstance(e.get("tipo"), str))
    return {"fuente": fuente, "entradas": tipos} if isinstance(fuente, str) and fuente else {}


def geo_de_servidor(meta: Any, esquema: Any) -> dict:
    """El `_meta.geo` que declaró el servidor, en el formato del núcleo.

    Sin `_meta.geo`, lo que se deduce del esquema (`geo_inferido`). El del kit pasa igual.
    """
    if not es_dialecto_terrnova(meta):
        return meta or geo_inferido(esquema)
    props = (esquema or {}).get("properties") if isinstance(esquema, dict) else None
    props = props if isinstance(props, dict) else {}
    # lo que el esquema ya dice por sí solo (una geometría GeoJSON, un `bbox`) se conserva; lo declarado manda
    inputs: dict[str, dict] = dict(geo_inferido(esquema).get("inputs") or {})
    for entrada in meta.get("entrada") or []:
        if isinstance(entrada, dict) and (par := _spec_de_entrada(entrada, props)) is not None:
            inputs[par[0]] = par[1]
    salida: dict[str, Any] = {"inputs": inputs} if inputs else {}
    salida["outputs"] = ["feature_collection"] if meta.get("salida") else []
    return salida


def _spec_de_entrada(entrada: dict, props: dict) -> tuple[str, dict] | None:
    """(argumento, spec del núcleo) de una entrada de Terrnova, o None si el núcleo no la pone."""
    args = [a for a in entrada.get("argumentos") or [] if isinstance(a, str)]
    tipo = entrada.get("tipo")
    if len(args) != 1 or args[0] not in props:
        return None
    nombre, prop = args[0], props[args[0]]
    if tipo == "bbox":
        return nombre, {"accepts": ["bbox"]}
    if tipo not in _GEOMETRIA_DE:
        return None
    spec: dict[str, Any] = {"accepts": ["geojson_geometry"],
                            "types": _tipos_de_geometria(prop) or [_GEOMETRIA_DE[tipo]]}
    for clave in _COPIADOS:
        valor = entrada.get(clave)
        if valor is None and clave in _EXTENSION and isinstance(prop, dict):
            valor = prop.get(_EXTENSION[clave])
        if valor is not None:
            spec[clave] = valor
    return nombre, spec
