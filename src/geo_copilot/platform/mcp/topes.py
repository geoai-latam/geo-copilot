"""Los TOPES de la geometría que pone el núcleo: la capa como UNA geometría del tipo que pide el
servicio y, antes de llamarlo, si lo que se enviaría cabe en lo que declara (`max_vertices`,
`max_lado_grados` y, en un corredor, el ancho `ancho_m`).

Por qué (plan cliente Terrnova, PR 5, 2026-11-29): los topes llegaban al spec (`dialecto.py`) pero
nadie los aplicaba. El límite de La Calera (3.834 vértices) y Bogotá (1,106° de alto) se enviaban
enteros, Terrnova cobraba y respondía `zona_demasiado_grande`, y el LLM no sabía de cuánto se pasaba.
Una vía de INVÍAS llegaba como MultiLineString de 62 tramos contiguos y se rechazaba sin unirlos.

Aquí no se simplifica ni se parte nada en silencio: si no cabe, NO se llama y se da el hecho con las
cifras (lo medido frente al tope) y lo que puede hacer el LLM (`ws_simplify`, `ws_buffer`, la
herramienta hermana de la misma fuente con otra entrada). Decide él.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

_M_POR_GRADO = 111_320.0  # metros por grado de latitud (y de longitud en el ecuador)
_MAX_HERMANAS = 6


def vertices(coords: Any) -> int:
    """Las posiciones de unas coordenadas GeoJSON (los anillos cuentan su vértice de cierre)."""
    if not isinstance(coords, (list, tuple)):  # shapely da tuplas; el JSON del servicio, listas
        return 0
    if coords and all(isinstance(c, (int, float)) for c in coords):
        return 1
    return sum(vertices(c) for c in coords)


def _num(x: float, decimales: int = 3) -> str:
    return f"{x:.{decimales}f}".replace(".", ",")


def ancho_de(spec: Any, args: dict) -> float | None:
    """El ancho TOTAL en metros del corredor (el argumento que el spec nombra en `ancho`), si vino."""
    nombre = (spec or {}).get("ancho") if isinstance(spec, dict) else None
    v = args.get(nombre) if isinstance(nombre, str) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def lados(geom: dict, ancho_m: float | None = None) -> tuple[float, float]:
    """(oeste-este, sur-norte) en grados del rectángulo de la geometría; en un corredor, con la mitad
    de `ancho_m` a cada lado (el rectángulo de su polígono, que es lo que el servicio consulta)."""
    from shapely.geometry import shape

    x0, y0, x1, y1 = shape(geom).bounds
    if ancho_m:
        dy = ancho_m / 2 / _M_POR_GRADO
        # la latitud más alejada del ecuador da el grado de longitud más corto: la cuenta más holgada
        dx = dy / max(math.cos(math.radians(max(abs(y0), abs(y1)) + dy)), 1e-6)
        x0, x1, y0, y1 = x0 - dx, x1 + dx, y0 - dy, y1 + dy
    return x1 - x0, y1 - y0


def tamano(geom: Any, spec: Any = None, args: dict | None = None) -> str:
    """« (Polygon de N vértices y 0,412° de lado)» de la geometría enviada; nada para un punto o un bbox.

    Con el lado medido el LLM lo compara con el tope de la descripción (hansen dice 0,1°).
    """
    if not (isinstance(geom, dict) and isinstance(geom.get("coordinates"), (list, tuple))):
        return ""
    if geom.get("type") in ("Point", "MultiPoint"):
        return ""
    n = vertices(geom["coordinates"])
    try:
        ancho_m = ancho_de(spec, args or {})
        lado = f" y {_num(max(lados(geom, ancho_m)))}° de lado" + (
            f", con {_num(ancho_m / 2, 0)} m a cada lado de la línea" if ancho_m else "")
    except Exception:  # noqa: BLE001 — una geometría que shapely no lee: basta con los vértices
        lado = ""
    return f" ({geom.get('type')} de {n} vértices{lado})"


# -- la capa como UNA geometría --------------------------------------------------------------------


def _hermano(nombre: str, entradas: dict, tipo: str) -> str | None:
    """El otro argumento geo de la misma herramienta que recibe `tipo` (el `poligono` de un `corredor`)."""
    return next((n for n, s in entradas.items() if n != nombre and tipo in ((s or {}).get("types") or [])), None)


def _lineas(geoms: list) -> Any:
    """Las líneas unidas por sus extremos (`linemerge`): 62 tramos contiguos de una vía son UNA línea.

    Sin `unary_union`: nodaría la línea donde se cruza consigo misma y la partiría en tramos.
    """
    from shapely.geometry import MultiLineString
    from shapely.ops import linemerge

    partes = [p for g in geoms for p in (getattr(g, "geoms", None) or [g]) if not p.is_empty]
    return linemerge(MultiLineString([list(p.coords) for p in partes]))


def una_geometria(fc: dict, tipos: list[str], nombre: str = "", entradas: dict | None = None,
                  args: dict | None = None) -> tuple[dict | None, str | None]:
    """La capa como UNA geometría GeoJSON de los tipos que acepta el servicio (o el motivo de no)."""
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    geoms = [g for f in fc.get("features", []) if f.get("geometry") and not (g := shape(f["geometry"])).is_empty]
    if not geoms:
        return None, "no tiene geometrías"
    if all(g.geom_type in ("LineString", "MultiLineString") for g in geoms):
        unida = _lineas(geoms)
    else:
        unida = unary_union([g if g.is_valid else g.buffer(0) for g in geoms])
    if unida.geom_type in tipos:
        return dict(mapping(unida)), None
    simple = {"MultiPolygon": "Polygon", "MultiLineString": "LineString", "MultiPoint": "Point"}
    multi = {v: k for k, v in simple.items()}
    if multi.get(unida.geom_type) in tipos:
        return {"type": multi[unida.geom_type], "coordinates": [mapping(unida)["coordinates"]]}, None
    return None, _motivo(unida, tipos, nombre, entradas or {}, args or {})


def _motivo(unida: Any, tipos: list[str], nombre: str, entradas: dict, args: dict) -> str:
    """Por qué la capa no es una geometría de `tipos`, con lo que la haría caber."""
    acepta = ", ".join(tipos)
    simple = {"MultiPolygon": "Polygon", "MultiLineString": "LineString", "MultiPoint": "Point"}
    if unida.geom_type == "MultiLineString" and "LineString" in tipos:
        return _corredor_multiparte(len(unida.geoms), nombre, entradas, args)
    if simple.get(unida.geom_type) in tipos and len(getattr(unida, "geoms", [])) > 1:
        return (f"es un {unida.geom_type} de {len(unida.geoms)} partes separadas y el servicio solo "
                f"acepta {acepta}: pásale una parte (`seleccion`) o di al usuario que no se puede de una vez")
    if "Point" in unida.geom_type and any("Polygon" in t for t in tipos):
        # Una dirección geocodificada es un punto: el servicio pide un área (navegador 2026-11-03)
        return (f"es {unida.geom_type}, sin área, y el servicio solo acepta {acepta}: pásale el "
                "límite del lugar o una zona alrededor del punto (`ws_buffer` de esa capa)")
    otro = ""
    if "Line" in unida.geom_type and (h := _hermano(nombre, entradas, "LineString")):
        ancho = (entradas.get(h) or {}).get("ancho")
        otro = f"; para una línea, esta herramienta tiene `{h}`" + (f" (con `{ancho}`)" if ancho else "")
    elif "Polygon" in unida.geom_type and (h := _hermano(nombre, entradas, "Polygon")):
        otro = f"; para un área, esta herramienta tiene `{h}`"
    return f"es {unida.geom_type} y `{nombre or 'el argumento'}` solo acepta {acepta}{otro}"


def _corredor_multiparte(partes: int, nombre: str, entradas: dict, args: dict) -> str:
    """El hecho de una línea que sigue en tramos tras unir los contiguos: el buffer y el argumento hermano."""
    texto = (f"es un MultiLineString de {partes} tramos separados (los que se tocan por sus extremos ya "
             f"se unieron) y `{nombre}` solo acepta una LineString")
    spec = entradas.get(nombre) or {}
    hermano = _hermano(nombre, entradas, "Polygon")
    if not (spec.get("ancho") and hermano):
        return texto + ": pásale un tramo (`seleccion`) o di al usuario que no se puede de una vez"
    ancho_m = ancho_de(spec, args)
    metros = f"meters={_num(ancho_m / 2, 0)}" if ancho_m else f"meters=la mitad de `{spec['ancho']}`"
    return (texto + f". El corredor entero es el buffer de la mitad del ancho a cada lado: "
            f"ws_buffer(dataset=\"{args.get(nombre)}\", {metros}, dissolve=true) y pasa esa capa en "
            f"`{hermano}`; o un solo tramo (`seleccion`) en `{nombre}`")


# -- antes de llamar ------------------------------------------------------------------------------


def fuera_de_tope(hub: McpHub | None, est: EstadoTool, pedidos: dict, enviados: dict) -> str | None:
    """None si cada geometría que se enviaría cabe en los topes declarados; si no, el motivo con las
    cifras (y la llamada NO se hace: el servicio cobraría y respondería `zona_demasiado_grande`)."""
    for nombre, spec in (((est.geo or {}).get("inputs") or {}) if est.geo else {}).items():
        geom = enviados.get(nombre)
        if not (isinstance(spec, dict) and isinstance(geom, dict) and "coordinates" in geom):
            continue
        if (motivo := _excede(nombre, spec, geom, pedidos.get(nombre), enviados)) is not None:
            return f"{motivo} No se llamó al servicio (no se cobró).{_hermanas(hub, est)}"
    return None


def _excede(nombre: str, spec: dict, geom: dict, ref: Any, args: dict) -> str | None:
    quien = f"`{ref}` en `{nombre}`" if isinstance(ref, str) else f"`{nombre}`"
    tope_v = spec.get("max_vertices")
    n = vertices(geom["coordinates"])
    if isinstance(tope_v, (int, float)) and n > tope_v:
        dataset = ref if isinstance(ref, str) else "<la capa>"
        return (f"{quien} sería un {geom.get('type')} de {n} vértices y el servicio acepta hasta "
                f"{int(tope_v)}. Para que quepa: ws_simplify(dataset=\"{dataset}\", max_vertices={int(tope_v)}) "
                "y vuelve a llamar con la capa que deja.")
    tope_l = spec.get("max_lado_grados")
    if not isinstance(tope_l, (int, float)):
        return None
    ancho_m = ancho_de(spec, args)
    ew, sn = lados(geom, ancho_m)
    if max(ew, sn) <= tope_l:
        return None
    con_ancho = f", con {_num(ancho_m / 2, 0)} m a cada lado de la línea," if ancho_m else ""
    return (f"{quien} mide {_num(ew)}° oeste-este × {_num(sn)}° sur-norte{con_ancho} y el servicio acepta "
            f"hasta {_num(float(tope_l), 2)}° de lado. Simplificar no achica el lado: hace falta una zona "
            "más pequeña (una parte, `seleccion`, `viewport`) o una herramienta de la misma fuente con otra "
            "entrada.")


def _hermanas(hub: McpHub | None, est: EstadoTool) -> str:
    """Las herramientas de la misma `_meta.terranova.fuente` con otra entrada (rectángulo, punto…)."""
    fuente = getattr(est, "fuente", "")
    if not fuente or hub is None:
        return ""
    otras = [f"`{e.nombre_llm}` (entrada: {', '.join(e.entradas) or 'sin zona'})"
             for e in hub.tools.values()
             if e.fuente == fuente and e.nombre_llm != est.nombre_llm and e.habilitada
             and e.entradas != est.entradas]
    if not otras:
        return ""
    return f" Misma fuente (`{fuente}`) con otra entrada: " + ", ".join(otras[:_MAX_HERMANAS]) + "."
