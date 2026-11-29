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


class IndiceDeFilas:
    """Ubica la fila de `datos.elementos` de cada rasgo, sin dar la misma fila a dos rasgos.

    Sin `geometria`, el rasgo trae solo su puntero (`properties.elemento`). Con `geometria: true`, Terrnova
    pone los atributos en el rasgo, en el orden de `datos.elementos`; pero un elemento sin ubicación no
    tiene rasgo (Bucaramanga, `ideam_captaciones_municipio`: 288 elementos y 168 rasgos, 2026-11-29) y
    desde ahí la posición ya no coincide: la fila es entonces la que tiene sus mismos valores.
    """

    def __init__(self, elementos: list | None) -> None:
        self.elementos = elementos or []
        self.tomadas: set[int] = set()
        self._por_valores: dict[str, list[int]] | None = None

    def _clave(self, d: dict, claves: list[str]) -> str:
        return json.dumps([[k, _valor_de_columna(d.get(k))] for k in claves], ensure_ascii=False, default=str)

    def _por_sus_valores(self, props: dict) -> int | None:
        if self._por_valores is None:
            self._por_valores = {}
            for i, f in enumerate(self.elementos):
                if isinstance(f, dict) and f:
                    self._por_valores.setdefault(self._clave(f, sorted(f)), []).append(i)
        claves = sorted(k for k in props if k != CLAVE_ELEMENTO)
        return next((i for i in self._por_valores.get(self._clave(props, claves), []) if i not in self.tomadas),
                    None)

    def ubicar(self, props: dict, posicion: int) -> tuple[int | None, bool]:
        """(el índice de la fila del rasgo, si la encontró por su puntero)."""
        if not self.elementos:
            return None, False
        i = props.get(CLAVE_ELEMENTO)
        if isinstance(i, int) and _entero(i) and 0 <= i < len(self.elementos) and isinstance(self.elementos[i], dict):
            self.tomadas.add(i)
            return i, True
        if (0 <= posicion < len(self.elementos) and posicion not in self.tomadas
                and isinstance(fila := self.elementos[posicion], dict) and fila and _es_su_fila(props, fila)):
            self.tomadas.add(posicion)
            return posicion, False
        if (j := self._por_sus_valores(props)) is not None:
            self.tomadas.add(j)
            return j, False
        return None, False

    def fuera(self) -> list:
        """Las filas que ningún rasgo tomó (elementos sin ubicación: no están en el mapa)."""
        return [f for i, f in enumerate(self.elementos) if i not in self.tomadas]


def _es_su_fila(props: dict, fila: dict) -> bool:
    return all(props.get(k) == v or props.get(k) == _valor_de_columna(v) for k, v in fila.items())


def unir_atributos(fc: Any, elementos: list | None) -> tuple[Any, int, list]:
    """(la colección con los atributos de cada rasgo, cuántos rasgos llevan su fila, las filas sin rasgo).

    Cada rasgo que apunta a una fila existente toma sus atributos; lo que el rasgo ya traía (salvo el
    puntero) se conserva encima. Uno que ya trae su fila cuenta como unido; uno sin fila queda como vino.
    """
    if not (isinstance(fc, dict) and isinstance(fc.get("features"), list) and elementos):
        return fc, 0, []
    indice, unidos, rasgos = IndiceDeFilas(elementos), 0, []
    for j, f in enumerate(fc["features"]):
        props = (f.get("properties") or {}) if isinstance(f, dict) else {}
        i, por_puntero = indice.ubicar(props, j)
        unidos += i is not None
        if not por_puntero or i is None:
            rasgos.append(f)
            continue
        resto = {k: v for k, v in props.items() if k != CLAVE_ELEMENTO}
        rasgos.append({**f, "properties": {**{k: _valor_de_columna(v) for k, v in elementos[i].items()}, **resto}})
    return {**fc, "features": rasgos}, unidos, indice.fuera()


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


def hechos_sin_filas(hechos: Any, capa: str, n: int, fuera: list | None = None) -> Any:
    """Los hechos con `datos.elementos` cambiado por cuántos son y dónde están (ya son la capa).

    Las filas iban dos veces en la observación (en los hechos y en el contenido de la capa) y se
    comían el tope: el aviso de la fuente quedaba recortado. Las que no tienen rasgo (sin ubicación)
    no están en la capa: siguen en los hechos, aparte.
    """
    if elementos_del_sobre(hechos) is None:
        return hechos
    datos = {**hechos["datos"], "elementos": (f"{n} elementos: están en la capa «{capa}» (sus atributos "
                                              "son las columnas de la capa)")}
    if fuera:
        datos["elementos_sin_ubicacion"] = fuera
    return {**hechos, "datos": datos}
