"""La capa ENTERA al materializar: si la fuente dice que hay más de lo que llegó, el núcleo sigue las páginas.

Por qué (plan cliente Terrnova, PR 7, 2026-11-28): se hacía una sola llamada. Una capa quedaba en 50 de
2.595 sedes, y si el LLM pedía `pagina: 2` aparecía una SEGUNDA capa con otras 50. Ahora, con la
`Policy.paginar` del servidor, la primera llamada pide el tamaño de página máximo que declara el esquema y,
mientras el total que declara la fuente (`datos.total` o `completitud.total`) pase de lo recibido, se piden
las páginas siguientes y todo se une en UNA capa. No se fía de `truncado`: manda el total.

El LLM decide: si pidió una página, un tamaño o un argumento de `no_si` (una lista de municipios), se hace
solo lo que pidió. El presupuesto (páginas, elementos y créditos por capa) va en el YAML.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from geo_copilot.core.logging import get_logger
from geo_copilot.platform.mcp.capa_rt1 import (
    CLAVE_ELEMENTO,
    IndiceDeFilas,
    elementos_del_sobre,
    total_declarado,
)
from geo_copilot.platform.mcp.config import PaginarPolicy, ServerConfig
from geo_copilot.platform.mcp.connection import McpError
from geo_copilot.platform.mcp.materializar import AVISOS_DEL_NUCLEO

if TYPE_CHECKING:
    from geo_copilot.platform.mcp.connection import McpConnection
    from geo_copilot.platform.mcp.hub import EstadoTool

logger = get_logger(__name__)

_SALIDAS_DE_CAPA = ("feature_collection", "feature_ref")


@dataclass(frozen=True)
class PlanDePaginas:
    pol: PaginarPolicy
    por_pagina: int | None


def _paginable(cfg: ServerConfig, est: EstadoTool) -> tuple[PaginarPolicy, dict] | None:
    """(la política, las propiedades del esquema) si las capas de esta tool se paginan; si no, None."""
    # getattr: los tests del juicio del LLM construyen la capacidad con un doble de la configuración
    pol = getattr(getattr(cfg, "policy", None), "paginar", None)
    props = (est.esquema or {}).get("properties")
    salidas = (est.geo or {}).get("outputs") or []
    if pol is None or not isinstance(props, dict) or pol.pagina not in props:
        return None
    if not any(s in salidas for s in _SALIDAS_DE_CAPA):
        return None  # la tool no produce una capa: no hay nada que completar
    return pol, props


def _pidio(pedidos: dict, arg: str, props: dict) -> bool:
    """Si el LLM pidió `arg` con un valor propio: el `default` del esquema es lo mismo que no pasarlo."""
    spec = props.get(arg)
    spec = spec if isinstance(spec, dict) else {}
    return arg in pedidos and not ("default" in spec and pedidos[arg] == spec["default"])


def preparar(cfg: ServerConfig, est: EstadoTool, pedidos: dict, args: dict) -> tuple[dict, PlanDePaginas | None]:
    """(los argumentos de la primera llamada, el plan) si esta llamada se pagina; si no, (args, None)."""
    if (paginable := _paginable(cfg, est)) is None:
        return args, None
    pol, props = paginable
    if _pidio(pedidos, pol.pagina, props) or _pidio(pedidos, pol.por_pagina, props) or any(
            k in pedidos for k in pol.no_si):
        return args, None  # el LLM pidió algo concreto: se hace eso
    args = {k: v for k, v in args.items() if k != pol.pagina}  # la primera página es la de por defecto
    maximo = (props.get(pol.por_pagina) or {}).get("maximum") if isinstance(props.get(pol.por_pagina), dict) else None
    if isinstance(maximo, int) and not isinstance(maximo, bool) and maximo > 0:
        tam = min(maximo, pol.max_elementos_capa)
        return {**args, pol.por_pagina: tam}, PlanDePaginas(pol, tam)
    return args, PlanDePaginas(pol, None)


def pista_de_paginas(cfg: ServerConfig, est: EstadoTool) -> str:
    """El hecho del cliente para la descripción de la tool: sin página ni tamaño, el núcleo trae la capa entera."""
    if (paginable := _paginable(cfg, est)) is None:
        return ""
    pol, _ = paginable
    tope = f"{pol.max_elementos_capa:,}".replace(",", ".")
    return (f" [Núcleo:] si no pasas `{pol.pagina}` ni `{pol.por_pagina}`, el núcleo trae la capa ENTERA, en una "
            f"sola capa (todas sus páginas, hasta {tope} elementos): pásalos solo si quieres una muestra o una "
            "página concreta.")


def _coleccion(gr: Any) -> tuple[dict, dict] | None:
    """(el artefacto de capa, su FeatureCollection) del GeoResult, si trae uno en línea."""
    if not (isinstance(gr, dict) and gr.get("geo_result") == "1"):
        return None
    for art in gr.get("artifacts") or []:
        if isinstance(art, dict) and art.get("kind") == "feature_collection" and isinstance(art.get("data"), dict):
            return art, art["data"]
    return None


def _creditos(gr: dict) -> float:
    c = (gr.get("facts") or {}).get("creditos")
    return float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else 0.0


class _Capa:
    """Lo acumulado: las filas de `elementos` de todas las páginas y los rasgos con su puntero (ya
    desplazado a la lista unida), sin repetidos.

    Se cuentan las FILAS contra el total, no los rasgos: un elemento sin ubicación no tiene rasgo
    (Bucaramanga, `ideam_captaciones_municipio`: 288 filas y 168 rasgos) y contar rasgos pedía una
    página de más y decía «incompleta» de una capa que ya estaba entera.
    """

    def __init__(self) -> None:
        self.rasgos: list[dict] = []
        self.elementos: list = []
        self.vistos: set[str] = set()
        self._filas_vistas: dict[str, int] = {}

    @property
    def cuantos(self) -> int:
        return max(len(self.rasgos), len(self.elementos))

    def _sumar_filas(self, elementos: list) -> list[int]:
        """Dónde queda cada fila de la página en la lista unida (una que ya llegó no se repite)."""
        destino: list[int] = []
        de_esta: dict[str, int] = {}
        for fila in elementos:
            huella = json.dumps(fila, sort_keys=True, ensure_ascii=False, default=str)
            if huella in self._filas_vistas:  # ya llegó en otra página
                destino.append(self._filas_vistas[huella])
                continue
            de_esta.setdefault(huella, len(self.elementos))
            destino.append(len(self.elementos))
            self.elementos.append(fila)
        self._filas_vistas.update(de_esta)
        return destino

    def sumar(self, fc: dict, elementos: list | None) -> int:
        """Añade una página; devuelve cuántas filas o rasgos nuevos trajo."""
        antes = len(self.elementos)
        destino = self._sumar_filas(elementos or [])
        indice, nuevos = IndiceDeFilas(elementos), len(self.elementos) - antes
        for j, f in enumerate(fc.get("features") or []):
            if not isinstance(f, dict):
                continue
            props = f.get("properties") or {}
            i, por_puntero = indice.ubicar(props, j)
            fila = (elementos or [])[i] if i is not None else None
            huella = json.dumps([f.get("geometry"), fila if fila is not None else props], sort_keys=True,
                                default=str)
            if huella in self.vistos:
                continue
            self.vistos.add(huella)
            # el puntero se desplaza a la lista unida; uno que no apunta a nada se quita (apuntaría a otra fila)
            props = {k: v for k, v in props.items() if k != CLAVE_ELEMENTO}
            if por_puntero and i is not None:
                props[CLAVE_ELEMENTO] = destino[i]
            self.rasgos.append({**f, "properties": props})
            nuevos += 1
        return nuevos


async def completar(con: McpConnection, tool: str, args: dict, gr: Any, plan: PlanDePaginas,
                    normalizar: Callable[[Any], Any]) -> Any:
    """El GeoResult de la primera página con TODA la capa (las páginas que faltan, unidas) y el hecho de
    cuánto quedó; o el mismo `gr` si no trae una capa o no declara un total."""
    hechos = (gr.get("facts") or {}) if isinstance(gr, dict) else {}
    total, primera = total_declarado(hechos), _coleccion(gr)
    if total is None or primera is None:
        return gr
    capa = _Capa()
    capa.sumar(primera[1], elementos_del_sobre(hechos))
    paginas, creditos, motivo = 1, _creditos(gr), None
    # lo que puede costar la página siguiente: la más cara hasta ahora (una primera página servida de la
    # caché cuesta 0, y con ella sola el tope de créditos no frenaba nada)
    mas_cara = creditos
    while capa.cuantos < total and motivo is None:
        motivo = _sin_presupuesto(plan.pol, paginas, capa.cuantos, creditos, mas_cara)
        if motivo:
            break
        paginas += 1
        pagina, motivo = await _pagina(con, tool, {**args, plan.pol.pagina: paginas}, normalizar, paginas)
        if pagina is None:
            break
        creditos += _creditos(pagina)
        mas_cara = max(mas_cara, _creditos(pagina))
        col = _coleccion(pagina)
        if col is None or not capa.sumar(col[1], elementos_del_sobre(pagina.get("facts") or {})):
            motivo = f"la página {paginas} no trajo elementos nuevos"
    return _unido(gr, primera[0], capa, total, paginas, creditos, motivo)


def _sin_presupuesto(pol: PaginarPolicy, paginas: int, n: int, gastados: float, por_pagina: float) -> str | None:
    if paginas >= pol.max_paginas:
        return f"se llegó al tope de {pol.max_paginas} páginas por capa"
    if n >= pol.max_elementos_capa:
        return f"se llegó al tope de {pol.max_elementos_capa:,} elementos por capa".replace(",", ".")
    if gastados + por_pagina > pol.max_creditos_por_capa:
        return f"la página siguiente pasaría el tope de {pol.max_creditos_por_capa:g} créditos por capa"
    return None


async def _pagina(con: McpConnection, tool: str, args: dict, normalizar: Callable[[Any], Any],
                  k: int) -> tuple[dict | None, str | None]:
    """(el GeoResult de la página k, None) o (None, por qué no se pudo)."""
    try:
        res = await con.call_tool(tool, args)
    except McpError as exc:
        return None, f"la página {k} falló: {str(exc)[:200]}"
    if res.isError:
        texto = " ".join(getattr(c, "text", "") for c in (res.content or []) if getattr(c, "text", None))
        return None, f"la página {k} falló: {texto[:200]}"
    gr = normalizar(res.structuredContent)
    if _coleccion(gr) is None:
        return None, f"la página {k} no trajo una capa"
    return gr, None


def _unido(gr: dict, art: dict, capa: _Capa, total: int, paginas: int, creditos: float, motivo: str | None) -> dict:
    n = capa.cuantos
    cuenta = f"{n:,} de {total:,}".replace(",", ".")
    detalle = f"{paginas} página{'s' if paginas != 1 else ''}, {creditos:g} créditos"
    if (sin_rasgo := len(capa.elementos) - len(capa.rasgos)) > 0:
        detalle += f"; {f'{sin_rasgo:,}'.replace(',', '.')} sin ubicación: están en los hechos, no en el mapa"
    if n >= total:
        aviso = (f"[Núcleo] capa completa: {cuenta} ({detalle}). Las páginas que piden los avisos de la fuente "
                 "ya están todas en la capa: no las pidas")
    else:
        aviso = f"[Núcleo] capa incompleta: {cuenta} ({detalle}): {motivo}"
    if paginas > 1 or n < total:
        logger.info("[mcp] paginación: %s", aviso)
    hechos = dict(gr.get("facts") or {})
    if isinstance(hechos.get("datos"), dict) and capa.elementos:
        hechos["datos"] = {**hechos["datos"], "elementos": capa.elementos}
    if paginas > 1:
        hechos["creditos"] = creditos
    art_unido = {**art, "data": {**art["data"], "features": capa.rasgos}}
    artefactos = [art_unido if a is art else a for a in gr.get("artifacts") or []]
    return {**gr, "artifacts": artefactos, "facts": hechos,
            AVISOS_DEL_NUCLEO: [*(gr.get(AVISOS_DEL_NUCLEO) or []), aviso]}
