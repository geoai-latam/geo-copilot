"""PR 7 (plan cliente Terrnova): al materializar, la capa sale ENTERA si la fuente dice que hay más.

Fixtures grabadas de producción (2026-11-29), `dane_sedes_educativas_municipio`:
- Zipaquirá (25899) con `por_pagina: 1000`: 112 de 112 en una página;
- Chía (25175) con `por_pagina: 100`: 100 + 35 = 135 (75 rurales y 60 urbanas), sin repetidos.
"""

from __future__ import annotations

import copy
from collections import Counter

import pytest

from geo_copilot.platform.mcp import hub as h
from geo_copilot.platform.mcp.config import PaginarPolicy
from geo_copilot.platform.mcp.connection import McpError
from tests.test_mcp_capa_rt1 import Store, hub_con, sobre

TOOL = "dane_sedes_educativas_municipio"


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    monkeypatch.setattr("geo_copilot.platform.workspace.context.store_actual", lambda: s)
    return s


def con_paginas(respuestas, *, maximo: int = 1000, **pol):
    hub, cfg, est, llamadas = hub_con(respuestas)
    cfg.policy.paginar = PaginarPolicy(no_si=["divipolas"], **pol)
    est.esquema = {"type": "object", "properties": {
        "municipio_divipola": {"type": "string"}, "pagina": {"type": "integer", "minimum": 1, "default": 1},
        "por_pagina": {"type": "integer", "minimum": 1, "maximum": maximo, "default": 50},
        "divipolas": {"type": "array", "items": {"type": "string"}}}}
    return hub, cfg, est, llamadas


def chia(args):
    """El servidor de Chía en páginas de 100, como responde producción."""
    assert args.get("por_pagina") == 100
    return sobre("chia_100_p2" if args.get("pagina") == 2 else "chia_100_p1")


def la_capa(store: Store) -> list[dict]:
    assert len(store.capas) == 1  # UNA capa, no una por página
    return next(iter(store.capas.values()))["features"]


@pytest.mark.asyncio
async def test_zipaquira_sale_entera_en_una_llamada_con_el_maximo_del_esquema(store):
    hub, cfg, est, llamadas = con_paginas(lambda a: sobre("zipa_1000"))
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25899"})
    assert llamadas == [{"municipio_divipola": "25899", "por_pagina": 1000}]
    feats = la_capa(store)
    assert len(feats) == 112 and len({f["properties"]["codigo_dane"] for f in feats}) == 112
    assert {"nombre", "sector", "zona"} <= set(feats[0]["properties"])
    assert "muestra" not in out.delta["result_layer_ref"]["name"]
    assert "capa completa: 112 de 112 (1 página" in out.observation
    # con `geometria: true` los rasgos ya traen sus atributos: las filas no se repiten en los hechos
    assert "112 elementos: están en la capa" in out.observation and "RECORTADO" not in out.observation
    assert out.args_enviados["por_pagina"] == 1000  # la traza dice lo que se envió


@pytest.mark.asyncio
async def test_chia_une_sus_dos_paginas_en_una_capa_sin_repetidos(store):
    hub, cfg, est, llamadas = con_paginas(chia, maximo=100)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert [c.get("pagina") for c in llamadas] == [None, 2]
    feats = la_capa(store)
    assert len(feats) == 135 and len({f["properties"]["codigo_dane"] for f in feats}) == 135
    assert Counter(f["properties"]["zona"] for f in feats) == {"RURAL": 75, "URBANO": 60}
    # cada rasgo con SU fila: la sede de la página 2 lleva sus propios atributos y su punto
    p2 = sobre("chia_100_p2")
    ultimo = feats[-1]
    assert ultimo["properties"]["nombre"] == p2["datos"]["elementos"][-1]["nombre"]
    assert ultimo["geometry"] == p2["geo_result"]["artifacts"][0]["data"]["features"][-1]["geometry"]
    assert "muestra" not in out.delta["result_layer_ref"]["name"]
    assert "capa completa: 135 de 135 (2 páginas" in out.observation
    assert out.delta["result_layer_ref"]["feature_count"] == 135


@pytest.mark.asyncio
async def test_si_el_llm_pide_una_pagina_se_hace_solo_eso(store):
    hub, cfg, est, llamadas = con_paginas(lambda a: sobre("chia_p2"))
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"},
                                {"municipio_divipola": "25175", "pagina": 2})
    assert llamadas == [{"municipio_divipola": "25175", "pagina": 2}]  # sin por_pagina añadido
    assert out.delta["result_layer_ref"]["name"].endswith("(muestra: 50 de 135)")
    assert "capa completa" not in out.observation and "capa incompleta" not in out.observation


@pytest.mark.asyncio
async def test_pasar_los_valores_por_defecto_es_no_pedir_nada(store):
    hub, cfg, est, llamadas = con_paginas(chia, maximo=100)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"},
                                {"municipio_divipola": "25175", "pagina": 1, "por_pagina": 50})
    assert [c.get("pagina") for c in llamadas] == [None, 2] and len(la_capa(store)) == 135
    assert "capa completa: 135 de 135" in out.observation


@pytest.mark.asyncio
async def test_un_tamano_propio_del_llm_se_respeta(store):
    hub, cfg, est, llamadas = con_paginas(lambda a: sobre("chia_p2"))
    await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175", "por_pagina": 10})
    assert llamadas == [{"municipio_divipola": "25175", "por_pagina": 10}]


def test_la_descripcion_dice_que_sin_pagina_viene_la_capa_entera():
    from geo_copilot.platform.mcp.paginar import pista_de_paginas

    _, cfg, est, _ = con_paginas(chia)
    assert "trae la capa ENTERA" in pista_de_paginas(cfg, est) and "5.000 elementos" in pista_de_paginas(cfg, est)
    est.geo = {"outputs": []}  # sin capa: nada que decir
    assert pista_de_paginas(cfg, est) == ""


@pytest.mark.asyncio
async def test_con_divipolas_no_se_pagina_ni_se_cambia_el_tamano(store):
    hub, cfg, est, llamadas = con_paginas(lambda a: sobre("chia_p2"))
    await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"divipolas": ["25175", "25899"]})
    assert llamadas == [{"divipolas": ["25175", "25899"]}]


@pytest.mark.asyncio
async def test_sin_policy_de_paginar_una_sola_llamada(store):
    hub, cfg, est, llamadas = hub_con([sobre("chia_p2")])
    await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert len(llamadas) == 1 and "por_pagina" not in llamadas[0]


@pytest.mark.asyncio
async def test_presupuesto_de_paginas_agotado_queda_como_muestra(store):
    hub, cfg, est, llamadas = con_paginas(chia, maximo=100, max_paginas=1)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert len(llamadas) == 1 and len(la_capa(store)) == 100
    assert out.delta["result_layer_ref"]["name"].endswith("(muestra: 100 de 135)")
    assert "capa incompleta: 100 de 135 (1 página, 0 créditos): se llegó al tope de 1 páginas" in out.observation


@pytest.mark.asyncio
async def test_presupuesto_de_creditos(store):
    def caro(args):
        s = copy.deepcopy(chia(args))
        s["creditos"] = 2
        return s

    hub, cfg, est, llamadas = con_paginas(caro, maximo=100, max_creditos_por_capa=3)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert len(llamadas) == 1
    assert "pasaría el tope de 3 créditos por capa" in out.observation


@pytest.mark.asyncio
async def test_si_falla_la_pagina_k_queda_lo_traido_y_se_dice(store):
    def falla(args):
        if args.get("pagina") == 2:
            raise McpError("fuente_lenta: la fuente no respondió a tiempo")
        return chia(args)

    hub, cfg, est, _ = con_paginas(falla, maximo=100)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert out.success and len(la_capa(store)) == 100
    assert "la página 2 falló: fuente_lenta" in out.observation
    assert out.delta["result_layer_ref"]["name"].endswith("(muestra: 100 de 135)")


def _predios(desde: int, n: int) -> dict:
    """Páginas que dicen `truncado` hasta el final y sin `datos.total`: manda `completitud.total`."""
    return {"contrato": "rt/1", "estado": "encontrado", "zona_usada": {"nombre": "CHÍA"},
            "datos": {"elementos": [{"npn": f"25175{desde + i:015d}"} for i in range(n)]},
            "procedencia": [{"completitud": {"vistos": 100, "total": 190, "truncado": True}}],
            "geo_result": {"geo_result": "1", "facts": {}, "artifacts": [{
                "kind": "feature_collection", "name": "predios", "crs": "EPSG:4326",
                "data": {"type": "FeatureCollection", "features": [
                    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-74.0 + (desde + i) / 1e4, 4.8]},
                     "properties": {"elemento": i}} for i in range(n)]}}]}}


@pytest.mark.asyncio
async def test_no_se_fia_de_truncado_y_para_en_una_pagina_repetida(store):
    hub, cfg, est, llamadas = con_paginas(
        lambda a: _predios(0, 100) if a.get("pagina") is None else _predios(100, 90), maximo=100)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    feats = la_capa(store)
    assert len(llamadas) == 2 and len(feats) == 190
    # el puntero de cada página apunta a SU fila: el rasgo 150 es el predio 150, no el 50 de la página 1
    assert feats[150]["properties"] == {"npn": f"25175{150:015d}"}
    assert len({f["properties"]["npn"] for f in feats}) == 190
    assert "capa completa: 190 de 190 (2 páginas" in out.observation

    store.capas.clear()
    hub, cfg, est, llamadas = con_paginas(lambda a: _predios(0, 100), maximo=100)  # la página 2 repite la 1
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert len(llamadas) == 2 and len(la_capa(store)) == 100
    assert "la página 2 no trajo elementos nuevos" in out.observation


def _captaciones(n: int, sin_punto: set[int]) -> dict:
    """Como `ideam_captaciones_municipio` con `geometria: true` (Bucaramanga, 2026-11-29: 288 elementos y 168
    rasgos): los rasgos traen sus atributos y no hay rasgo para un elemento sin ubicación."""
    filas = [{"id_captacion": i, "autoridad": "CDMB"} for i in range(n)]
    return {"contrato": "rt/1", "estado": "encontrado", "zona_usada": {"nombre": "BUCARAMANGA"},
            "datos": {"total": n, "elementos": filas},
            "procedencia": [{"completitud": {"vistos": n, "total": n, "truncado": False}}],
            "geo_result": {"geo_result": "1", "facts": {}, "artifacts": [{
                "kind": "feature_collection", "name": "captaciones", "crs": "EPSG:4326",
                "data": {"type": "FeatureCollection", "features": [
                    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.1 + i / 1e3, 7.1]},
                     "properties": dict(filas[i])} for i in range(n) if i not in sin_punto]}}]}}


@pytest.mark.asyncio
async def test_los_elementos_sin_ubicacion_no_piden_otra_pagina_ni_se_pierden(store):
    hub, cfg, est, llamadas = con_paginas(lambda a: _captaciones(6, {1, 4}))
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "68001"})
    assert len(llamadas) == 1  # las 6 filas llegaron: no hay página que pedir
    feats = la_capa(store)
    assert [f["properties"]["id_captacion"] for f in feats] == [0, 2, 3, 5]
    assert "muestra" not in out.delta["result_layer_ref"]["name"]  # está entera: 2 no tienen punto
    assert "capa completa: 6 de 6 (1 página, 0 créditos; 2 sin ubicación: están en los hechos, no en el mapa)" in out.observation
    # las dos sin punto no están en la capa: siguen en los hechos, aparte
    assert out.facts["datos"]["elementos_sin_ubicacion"] == [{"id_captacion": 1, "autoridad": "CDMB"},
                                                           {"id_captacion": 4, "autoridad": "CDMB"}]
    assert "4 elementos: están en la capa" in out.observation


@pytest.mark.asyncio
async def test_sin_paginar_los_sin_ubicacion_tampoco_se_pierden(store):
    hub, cfg, est, _ = hub_con([_captaciones(6, {0})])
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "68001"})
    assert "muestra" not in out.delta["result_layer_ref"]["name"]
    assert out.facts["datos"]["elementos_sin_ubicacion"] == [{"id_captacion": 0, "autoridad": "CDMB"}]
    assert len(la_capa(store)) == 5


@pytest.mark.asyncio
async def test_una_primera_pagina_gratis_de_la_cache_no_desactiva_el_tope_de_creditos(store):
    """Producción (2026-11-29): la primera llamada servida de la caché cuesta 0 y las demás cobran; con
    solo la primera como estimación el tope de créditos no frenaba ninguna página."""
    def caro(args):
        s = copy.deepcopy(_predios(100 * ((args.get("pagina") or 1) - 1), 100))
        s["procedencia"][0]["completitud"]["total"] = 500
        s["creditos"] = 0 if args.get("pagina") is None else 20
        return s

    hub, cfg, est, llamadas = con_paginas(caro, maximo=100, max_creditos_por_capa=30)
    out = await h.ejecutar_tool(hub, cfg, TOOL, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    assert len(llamadas) == 2  # la página 3 costaría otros 20: 40 > 30
    assert "capa incompleta: 200 de 500 (2 páginas, 20 créditos): la página siguiente pasaría el tope de 30" \
        in out.observation


def test_el_resumen_por_campo_no_deja_fuera_los_cortos_por_uno_largo():
    from geo_copilot.platform.mcp.materializar import _resumen_que_cabe

    obs = {"contenido": {"campos": {"a": {"distintos": 2}, "largo": {"ejemplos": ["x" * 500]},
                                    "b": {"distintos": 3}}}}
    _resumen_que_cabe(obs, lambda c: len(str(c)) < 300)
    assert obs["contenido"]["campos"] == {"a": {"distintos": 2}, "b": {"distintos": 3}}
    assert obs["contenido"]["otras_columnas"] == ["largo"]
