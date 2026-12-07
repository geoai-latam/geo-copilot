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


def _listas_recortables(valor: Any, ruta: tuple = ()) -> list[tuple]:
    """Las rutas de las listas de más de un elemento dentro de `valor`, también las que van dentro de
    otra lista (`capas[0].filas`): cualquiera puede acortarse si hace falta."""
    if isinstance(valor, dict):
        return [r for c, v in valor.items() for r in _listas_recortables(v, (*ruta, c))]
    if isinstance(valor, list):
        dentro = [r for i, v in enumerate(valor) for r in _listas_recortables(v, (*ruta, i))]
        return [ruta, *dentro] if len(valor) > 1 else dentro
    return []


def _en(valor: Any, ruta: tuple) -> Any:
    for c in ruta:
        valor = valor[c]
    return valor


def _con_lista(valor: Any, ruta: tuple, lista: list) -> Any:
    """Copia de `valor` con la lista de `ruta` cambiada por `lista` (solo se copia el camino)."""
    if not ruta:
        return lista
    c, resto = ruta[0], ruta[1:]
    if isinstance(valor, list):
        copia = list(valor)
        copia[c] = _con_lista(valor[c], resto, lista)
        return copia
    return {**valor, c: _con_lista(valor[c], resto, lista)}


def _aviso_no_vistas(faltan: int) -> str:
    return f"…y {faltan} elementos más que NO viste (no los nombres ni los cuentes)"


def _peso_propio(datos: Any, rutas: list[tuple]) -> dict[tuple, int]:
    """Lo que pesa cada lista SIN las listas que lleva dentro: así se acortan primero las filas de
    cada capa y no la lista de capas (que perdería capas enteras)."""
    peso = {r: len(_texto(_en(datos, r))) for r in rutas}
    propio = dict(peso)
    for r in rutas:
        madre = next((r[:i] for i in range(len(r) - 1, -1, -1) if r[:i] in peso), None)
        if madre is not None:
            propio[madre] -= peso[r]
    return propio


def _primeras_que_caben(filas: list, largo_max: int) -> list:
    """Las primeras filas de `filas` (al menos una) y la cuenta de las demás, cuyo JSON quepa en
    `largo_max`. Cada fila se mide UNA vez: el largo de la lista es aditivo («[», «, », «]»)."""
    n, acum, k = len(filas), 0, 1
    for i in range(1, n):
        acum += len(_texto(filas[i - 1]))
        if 2 + acum + 2 * i + len(_texto(_aviso_no_vistas(n - i))) > largo_max:
            break
        k = i
    return [*filas[:k], _aviso_no_vistas(n - k)]


def acortar_lo_mas_pesado(datos: Any, limite: int) -> Any | None:
    """`datos` con sus listas acortadas EMPEZANDO POR LA QUE MÁS PESA, solo lo necesario para que su
    JSON quepa en `limite` (con la cuenta de lo no visto); None si ni dejando un elemento por lista cabe.

    La Merced: 3 filas de norma complementaria (≈1,5k) desplazaban las 2 de patrimonio; acortar todas
    por igual dejaba ver el BIC pero no el sector de interés urbanístico. Lineal en el tamaño: el largo
    total se lleva por cuenta (reemplazar una lista cambia el largo en lo que cambia ella), no se
    vuelve a serializar todo por cada intento (5 000 filas tardaban 15 s y paraban el servidor)."""
    total = len(_texto(datos))
    if total <= limite:
        return datos
    rutas = _listas_recortables(datos)
    propio = _peso_propio(datos, rutas)
    for ruta in sorted(rutas, key=lambda r: propio[r], reverse=True):
        try:
            filas = _en(datos, ruta)
        except (IndexError, KeyError):  # iba dentro de un elemento que ya se quitó
            continue
        largo = len(_texto(filas))
        nuevas = _primeras_que_caben(filas, largo - (total - limite))
        if len(_texto(nuevas)) >= largo:  # quitar una fila corta no compensa la cuenta que la sustituye
            continue
        datos = _con_lista(datos, ruta, nuevas)
        total += len(_texto(nuevas)) - largo
        if total <= limite:
            return datos
    return None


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
        envoltura = len(_texto({**nucleo, "datos": None})) - len("null")
        for limite in (max_chars - reserva, max_chars):
            if (acortados := acortar_lo_mas_pesado(datos, limite - envoltura)) is not None:
                break
        else:
            return None
        con_datos = {**nucleo, "datos": acortados}
    cabe = cabe_en(max_chars)
    salida = _sumar_mientras_quepa(con_datos, "avisos", avisos, cabe)
    return _sumar_mientras_quepa(salida, "procedencia", _lista(hechos, "procedencia"), cabe)
