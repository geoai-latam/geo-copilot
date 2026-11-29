"""La capa que deja un sobre `rt/1` (Terrnova): con sus atributos, un nombre que se distingue y la marca de
cuánto trae de lo que hay.

Por qué (plan cliente Terrnova, PR 6, 2026-11-28): cada rasgo del `geo_result` trae solo
`properties.elemento` (su posición en `datos.elementos`), y los atributos van en `datos.elementos`. Sin
unirlos, la capa quedaba sin columnas: el popup no tenía nombre ni sector y la simbología «por sector» no
tenía con qué. Dos consultas a la misma fuente dejaban dos capas con el mismo nombre, que `_id_por_nombre`
no resuelve; y una página de 50 de 135 no decía que era una muestra.

Todo sale del sobre (hechos del contrato), sin interpretar el contenido.
"""

from __future__ import annotations

import json
from typing import Any

#: La clave con que cada rasgo del `geo_result` apunta a su fila de `datos.elementos`.
CLAVE_ELEMENTO = "elemento"


def es_rt1(hechos: Any) -> bool:
    return isinstance(hechos, dict) and hechos.get("contrato") == "rt/1"


def elementos_del_sobre(hechos: Any) -> list | None:
    datos = hechos.get("datos") if es_rt1(hechos) else None
    elementos = datos.get("elementos") if isinstance(datos, dict) else None
    return elementos if isinstance(elementos, list) else None


def _valor_de_columna(v: Any) -> Any:
    """Un atributo como columna: lo anidado va como texto JSON (una columna no guarda objetos)."""
    return json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v


def fila_del_rasgo(props: dict, posicion: int, elementos: list | None) -> tuple[dict | None, bool]:
    """(la fila de `datos.elementos` de un rasgo, si la encontró por su puntero).

    Sin `geometria`, el rasgo trae solo su puntero (`properties.elemento`). Con `geometria: true`, Terrnova
    pone los atributos en el rasgo, en el mismo orden que `datos.elementos`: su fila es la de su posición si
    el rasgo ya la contiene.
    """
    if not elementos:
        return None, False
    i = props.get(CLAVE_ELEMENTO)
    if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(elementos) and isinstance(elementos[i], dict):
        return elementos[i], True
    if 0 <= posicion < len(elementos) and isinstance(fila := elementos[posicion], dict) and fila and all(
            props.get(k) == _valor_de_columna(v) for k, v in fila.items()):
        return fila, False
    return None, False


def unir_atributos(fc: Any, elementos: list | None) -> tuple[Any, int]:
    """(la colección con los atributos de cada rasgo, cuántos rasgos llevan su fila).

    Cada rasgo que apunta a una fila existente toma sus atributos; lo que el rasgo ya traía (salvo el
    puntero) se conserva encima. Uno que ya trae su fila cuenta como unido; uno sin fila queda como vino.
    """
    if not (isinstance(fc, dict) and isinstance(fc.get("features"), list) and elementos):
        return fc, 0
    unidos, rasgos = 0, []
    for j, f in enumerate(fc["features"]):
        props = (f.get("properties") or {}) if isinstance(f, dict) else {}
        fila, por_puntero = fila_del_rasgo(props, j, elementos)
        unidos += fila is not None
        if not por_puntero or fila is None:
            rasgos.append(f)
            continue
        resto = {k: v for k, v in props.items() if k != CLAVE_ELEMENTO}
        rasgos.append({**f, "properties": {**{k: _valor_de_columna(v) for k, v in fila.items()}, **resto}})
    return {**fc, "features": rasgos}, unidos


def total_declarado(hechos: Any) -> int | None:
    """Cuántos elementos dice la fuente que hay en total: `datos.total` o, si no, la `completitud.total`."""
    if not es_rt1(hechos):
        return None
    datos = hechos.get("datos")
    if isinstance(datos, dict) and _entero(datos.get("total")):
        return int(datos["total"])
    totales = [p["completitud"]["total"] for p in hechos.get("procedencia") or []
               if isinstance(p, dict) and isinstance(p.get("completitud"), dict)
               and _entero(p["completitud"].get("total"))]
    return max(totales) if totales else None


def _entero(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def nombre_descriptivo(nombre: str, hechos: Any) -> str:
    """El nombre de la fuente más la zona que la fuente dice que usó (`zona_usada.nombre`), si la da."""
    zona = hechos.get("zona_usada") if es_rt1(hechos) else None
    lugar = zona.get("nombre") if isinstance(zona, dict) else None
    if not (isinstance(lugar, str) and lugar.strip()):
        return nombre
    base = nombre if len(nombre) <= 45 else nombre[:44].rstrip() + "…"
    return f"{base} · {lugar.strip()}"


def nombres_en_uso(working: dict) -> set[str]:
    """Los nombres (sin mayúsculas) de las capas del mapa y del resultado actual del turno."""
    capas = (working.get("map_context") or {}).get("layers") or []
    nombres = {str(c.get("name") or "").strip().casefold() for c in capas if isinstance(c, dict)}
    ref = working.get("result_layer_ref")
    if isinstance(ref, dict) and ref.get("name"):
        nombres.add(str(ref["name"]).strip().casefold())
    return nombres - {""}


def nombre_unico(nombre: str, usados: set[str]) -> str:
    """`nombre` o, si ya hay una capa que se llama así, `nombre (2)`, `nombre (3)`…"""
    if nombre.strip().casefold() not in usados:
        return nombre
    n = 2
    while f"{nombre} ({n})".strip().casefold() in usados:
        n += 1
    return f"{nombre} ({n})"


def marca_rt1(hechos: Any, recibidos: int | None) -> str | None:
    """«(muestra: 50 de 135)» si la fuente dice que hay más de los que llegaron a la capa."""
    total = total_declarado(hechos)
    if total is None or not recibidos or recibidos >= total:  # una capa vacía no es una muestra
        return None
    return f"(muestra: {recibidos:,} de {total:,})".replace(",", ".")


def hechos_sin_filas(hechos: Any, capa: str, n: int) -> Any:
    """Los hechos con `datos.elementos` cambiado por cuántos son y dónde están (ya son la capa).

    Las filas iban dos veces en la observación (en los hechos y en el contenido de la capa) y se
    comían el tope: el aviso de la fuente quedaba recortado.
    """
    if elementos_del_sobre(hechos) is None:
        return hechos
    datos = {**hechos["datos"], "elementos": (f"{n} elementos: están en la capa «{capa}» (sus atributos "
                                              "son las columnas de la capa)")}
    return {**hechos, "datos": datos}
