"""FÓRMULA LIBRE sobre las bandas de una escena (EVI, SAVI, BSI o la que pida el agente).

La expresión se analiza con `ast` y se evalúa con numpy recorriendo SOLO nodos de una lista blanca:
números, nombres de banda, + − × ÷ y potencia con exponente constante pequeño, comparaciones y unas
pocas funciones (abs, sqrt, log, minimum, maximum, where). Nunca `eval`: ni atributos, ni índices,
ni llamadas a otra cosa, ni nombres que no sean bandas.

Idea de las herramientas de band math de chuk-mcp-stac (IBM, Apache-2.0) y satellite-mcp (MIT);
la implementación es propia.
"""

from __future__ import annotations

import ast
from typing import Any

import numpy as np

MAX_LARGO = 200
MAX_NODOS = 80
MAX_EXPONENTE = 4

_BINARIOS = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide,
             ast.Pow: np.power}
_COMPARACIONES = {ast.Lt: np.less, ast.Gt: np.greater, ast.LtE: np.less_equal, ast.GtE: np.greater_equal}
_FUNCIONES = {"abs": (1, np.abs), "sqrt": (1, np.sqrt), "log": (1, np.log), "minimum": (2, np.minimum),
              "maximum": (2, np.maximum), "where": (3, np.where)}

#: Índices de la literatura que no son una diferencia normalizada de dos bandas.
RECETAS: dict[str, dict[str, Any]] = {
    "evi": {"nombre": "EVI", "expr": "2.5 * (nir - red) / (nir + 6 * red - 7.5 * blue + 1)",
            "rango": (-0.2, 1.0), "dominio": (-1.0, 1.0), "colormap": "rdylgn",
            "lectura": "vegetación mejorado (Huete 2002): como el NDVI pero no se satura en bosque denso "
                       "y corrige el efecto de la atmósfera con el azul; >0,5 = vegetación densa"},
    "savi": {"nombre": "SAVI", "expr": "1.5 * (nir - red) / (nir + red + 0.5)",
             "rango": (-0.2, 1.0), "dominio": (-1.5, 1.5), "colormap": "rdylgn",
             "lectura": "vegetación ajustado al suelo (Huete 1988, L=0,5): mejor que el NDVI donde la "
                        "vegetación es rala y se ve el suelo (pastos, cultivos jóvenes, zonas secas)"},
    "bsi": {"nombre": "BSI", "expr": "((swir16 + red) - (nir + blue)) / ((swir16 + red) + (nir + blue))",
            "rango": (-0.5, 0.5), "dominio": (-1.0, 1.0), "colormap": "rdylgn_r",
            "lectura": "suelo desnudo (Rikimaru 2002): alto = suelo expuesto (tierra removida, minería, "
                       "cultivo recién arado, vías nuevas); bajo = vegetación o agua"},
}


def fuera_de_dominio(datos: np.ndarray, dominio: tuple[float, float] | None) -> int:
    """Pone NaN (in situ) donde el índice sale de su dominio físico y devuelve cuántos fueron.

    El EVI, p. ej., tiene un denominador que se acerca a 0 en bordes de nube, agua o sombra y da
    valores de ±80 que arruinan la media; la literatura lo acota a [-1, 1]. Se DECLARA cuántos se
    descartaron (como los descartes del NDVI), no se filtra en silencio."""
    if dominio is None:
        return 0
    with np.errstate(invalid="ignore"):
        fuera = np.isfinite(datos) & ((datos < dominio[0]) | (datos > dominio[1]))
    datos[fuera] = np.nan
    return int(fuera.sum())


class FormulaInvalida(ValueError):
    """La expresión no se puede evaluar con seguridad (mensaje apto para el LLM)."""


def analizar(expr: str, bandas_validas: set[str]) -> tuple[ast.Expression, list[str]]:
    """Valida la expresión y devuelve su árbol y las bandas que usa (en orden de aparición)."""
    if not expr or len(expr) > MAX_LARGO:
        raise FormulaInvalida(f"la fórmula debe tener entre 1 y {MAX_LARGO} caracteres")
    try:
        arbol = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise FormulaInvalida(f"la fórmula no se entiende: {exc.msg}") from None
    nodos = list(ast.walk(arbol))
    if len(nodos) > MAX_NODOS:
        raise FormulaInvalida(f"la fórmula es demasiado larga (más de {MAX_NODOS} elementos)")
    usadas: list[str] = []
    for nodo in nodos:
        _validar_nodo(nodo, bandas_validas, usadas)
    if not usadas:
        raise FormulaInvalida("la fórmula no usa ninguna banda")
    return arbol, usadas


def _validar_nodo(nodo: ast.AST, bandas: set[str], usadas: list[str]) -> None:
    if isinstance(nodo, (ast.Expression, ast.Load, ast.UAdd, ast.USub, *_BINARIOS, *_COMPARACIONES)):
        return
    if isinstance(nodo, (ast.Constant, ast.Name)):
        _validar_hoja(nodo, bandas, usadas)
    elif isinstance(nodo, ast.BinOp):
        _validar_binario(nodo)
    elif isinstance(nodo, ast.UnaryOp):
        if not isinstance(nodo.op, (ast.UAdd, ast.USub)):
            raise FormulaInvalida("operador unario no admitido")
    elif isinstance(nodo, ast.Compare):
        if len(nodo.ops) != 1 or type(nodo.ops[0]) not in _COMPARACIONES:
            raise FormulaInvalida("solo comparaciones simples: <, >, <=, >=")
    elif isinstance(nodo, ast.Call):
        _validar_llamada(nodo)
    else:
        raise FormulaInvalida(f"elemento no admitido en la fórmula: {type(nodo).__name__}")


def _validar_hoja(nodo: ast.Constant | ast.Name, bandas: set[str], usadas: list[str]) -> None:
    """Un número, una banda o el nombre de una función admitida (la llamada se valida aparte)."""
    if isinstance(nodo, ast.Constant):
        if isinstance(nodo.value, bool) or not isinstance(nodo.value, (int, float)):
            raise FormulaInvalida("solo se admiten números como constantes")
        return
    if nodo.id in _FUNCIONES:
        return
    if nodo.id not in bandas:
        raise FormulaInvalida(f"«{nodo.id}» no es una banda; bandas: {', '.join(sorted(bandas))}")
    if nodo.id not in usadas:
        usadas.append(nodo.id)


def _validar_binario(nodo: ast.BinOp) -> None:
    if type(nodo.op) not in _BINARIOS:
        raise FormulaInvalida("operador no admitido; usa + - * / **")
    if isinstance(nodo.op, ast.Pow):
        exp = nodo.right
        valor = -exp.operand.value if isinstance(exp, ast.UnaryOp) and isinstance(exp.op, ast.USub) \
            and isinstance(exp.operand, ast.Constant) else getattr(exp, "value", None)
        if not isinstance(valor, (int, float)) or isinstance(valor, bool) or abs(valor) > MAX_EXPONENTE:
            raise FormulaInvalida(f"el exponente debe ser un número entre -{MAX_EXPONENTE} y {MAX_EXPONENTE}")


def _validar_llamada(nodo: ast.Call) -> None:
    if not isinstance(nodo.func, ast.Name) or nodo.func.id not in _FUNCIONES:
        raise FormulaInvalida(f"funciones admitidas: {', '.join(_FUNCIONES)}")
    if nodo.keywords:
        raise FormulaInvalida("las funciones no admiten argumentos con nombre")
    aridad = _FUNCIONES[nodo.func.id][0]
    if len(nodo.args) != aridad:
        raise FormulaInvalida(f"{nodo.func.id} recibe {aridad} argumento(s)")


def evaluar(arbol: ast.Expression, valores: dict[str, np.ndarray]) -> np.ndarray:
    """Evalúa un árbol YA validado por `analizar`. Divisiones por cero y dominios inválidos → NaN."""
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        out = np.asarray(_nodo(arbol.body, valores), dtype="float32")
    return np.where(np.isfinite(out), out, np.nan).astype("float32")


def _nodo(n: ast.AST, v: dict[str, np.ndarray]) -> Any:
    if isinstance(n, ast.Constant):
        return float(n.value)
    if isinstance(n, ast.Name):
        if n.id not in v:   # p. ej. «where» suelto, sin llamarlo
            raise FormulaInvalida(f"«{n.id}» se usa como valor y no lo es")
        return v[n.id]
    if isinstance(n, ast.BinOp):
        return _BINARIOS[type(n.op)](_nodo(n.left, v), _nodo(n.right, v))
    if isinstance(n, ast.UnaryOp):
        x = _nodo(n.operand, v)
        return -x if isinstance(n.op, ast.USub) else x
    if isinstance(n, ast.Compare):
        return _COMPARACIONES[type(n.ops[0])](_nodo(n.left, v), _nodo(n.comparators[0], v)).astype("float32")
    if isinstance(n, ast.Call):
        return _FUNCIONES[n.func.id][1](*(_nodo(a, v) for a in n.args))  # type: ignore[attr-defined]
    raise FormulaInvalida(f"elemento no admitido: {type(n).__name__}")  # no llega: ya se validó
