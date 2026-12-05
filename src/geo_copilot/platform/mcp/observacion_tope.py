"""Un resultado que no cabe en la observación: se reparte el tope por prioridad, no se corta la cola.

Demo 2026-12-05 (acto 1, La Merced): `pot_en_punto` de Terrnova devuelve 13 capas del POT en `datos`
y 22 avisos. Los avisos (≈2,8k caracteres) iban delante de `datos` y el corte por el final dejaba ver
unos 200 caracteres de los datos: el agente no vio que el inmueble es un Bien de Interés Cultural
(estaba en `datos.patrimonio`) y respondió que no había declaratoria.

Prioridad: lo que la fuente dice del resultado (`estado`, `errores`) y TODAS las claves de `datos`,
con las listas largas acortadas y la cuenta de lo no visto; después los avisos que quepan; después
la procedencia que quepa. Lo que queda fuera se dice (cuántos), nunca se calla.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any


def _texto(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False, default=str)


def sin_nulos(valor: Any) -> Any:
    """`valor` sin los campos vacíos (None) de sus objetos: no dicen nada y ocupan (rt/1 los repite por fila)."""
    if isinstance(valor, list):
        return [sin_nulos(v) for v in valor]
    if isinstance(valor, dict):
        return {c: sin_nulos(v) for c, v in valor.items() if v is not None}
    return valor


def _listas_de_filas(valor: Any, ruta: tuple = ()) -> list[tuple]:
    """Las rutas de las listas de filas (objetos) dentro de `valor`. Una lista de valores sueltos (p. ej.
    los nombres de las capas consultadas) no es de filas: va entera."""
    if isinstance(valor, dict):
        return [r for c, v in valor.items() for r in _listas_de_filas(v, (*ruta, c))]
    if isinstance(valor, list) and any(isinstance(v, dict) for v in valor):
        return [ruta]
    return []


def _en(valor: Any, ruta: tuple) -> Any:
    for c in ruta:
        valor = valor[c]
    return valor


def _con_lista(valor: Any, ruta: tuple, lista: list) -> Any:
    """Copia de `valor` con la lista de `ruta` cambiada por `lista`."""
    if not ruta:
        return lista
    return {**valor, ruta[0]: _con_lista(valor[ruta[0]], ruta[1:], lista)}


def _aviso_no_vistas(faltan: int) -> str:
    return f"…y {faltan} elementos más que NO viste (no los nombres ni los cuentes)"


def acortar_lo_mas_pesado(datos: Any, cabe: Callable[[Any], bool]) -> Any | None:
    """`datos` con sus listas de filas acortadas EMPEZANDO POR LA QUE MÁS PESA, solo lo necesario para
    que quepa (con la cuenta de lo no visto); None si ni dejando una fila por lista cabe.

    La Merced: 3 filas de norma complementaria (≈1,5k) desplazaban las 2 de patrimonio; acortar todas
    por igual dejaba ver el BIC pero no el sector de interés urbanístico."""
    rutas = sorted(_listas_de_filas(datos), key=lambda r: len(_texto(_en(datos, r))), reverse=True)
    for ruta in rutas:
        if cabe(datos):
            return datos
        filas = _en(datos, ruta)
        for k in range(len(filas) - 1, 0, -1):
            datos = _con_lista(datos, ruta, [*filas[:k], _aviso_no_vistas(len(filas) - k)])
            if cabe(datos):
                return datos
    return datos if cabe(datos) else None


def _sumar_mientras_quepa(base: dict, campo: str, items: list, cabe: Callable[[dict], bool]) -> dict:
    """`base` con los primeros elementos de `items` en `campo` que quepan, y cuántos quedaron fuera
    (la cuenta también tiene que caber: se mide con ella puesta)."""

    def con(n: int) -> dict:
        salida = {**base, campo: items[:n]} if n else dict(base)
        if n < len(items):
            salida[f"{campo}_omitidos"] = len(items) - n
        return salida

    n = 0
    while n < len(items) and cabe(con(n + 1)):
        n += 1
    return con(n) if cabe(con(n)) else base


def _lista(hechos: dict, campo: str) -> list:
    valor = hechos.get(campo)
    return valor if isinstance(valor, list) else []


def repartir(hechos: dict, max_chars: int) -> dict | None:
    """Los hechos que caben en `max_chars` (su JSON), por prioridad; None si ni `datos` acortado cabe.

    Si los datos hay que acortarlos de todos modos, los avisos tienen reservado hasta un tercio del
    tope: uno de ellos puede ser el de paginación («van los elementos 1-50 de 112»), sin el cual una
    página se presentaba como el total.
    """
    if not isinstance(hechos.get("datos"), (dict, list)):
        return None
    avisos = _lista(hechos, "avisos")
    reserva = min(len(_texto(avisos)) if avisos else 0, max_chars // 3)

    def cabe_en(limite: int) -> Callable[[dict], bool]:
        return lambda d: len(_texto(d)) <= limite

    nucleo = {c: hechos[c] for c in ("estado", "errores") if hechos.get(c) not in (None, [], {})}
    datos = sin_nulos(hechos["datos"])
    # 1) los datos ENTEROS, aunque los avisos se queden con menos sitio; 2) si hay que acortarlos de
    # todos modos, con sitio para los avisos (el de paginación); 3) acortados, con el tope entero
    con_datos = {**nucleo, "datos": datos}
    if not cabe_en(max_chars)(con_datos):
        for limite in (max_chars - reserva, max_chars):
            cabe_limite = cabe_en(limite)
            acortados = acortar_lo_mas_pesado(datos, lambda d: cabe_limite({**nucleo, "datos": d}))  # noqa: B023
            if acortados is not None:
                break
        else:
            return None
        con_datos = {**nucleo, "datos": acortados}
    cabe = cabe_en(max_chars)
    salida = _sumar_mientras_quepa(con_datos, "avisos", avisos, cabe)
    return _sumar_mientras_quepa(salida, "procedencia", _lista(hechos, "procedencia"), cabe)
