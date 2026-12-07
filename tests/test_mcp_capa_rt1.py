"""PR 6 (plan cliente Terrnova): la capa de un sobre `rt/1` sale con columnas, un nombre que se distingue y
la marca de cuánto trae de lo que hay.

Fixture grabada de producción (2026-11-29): `dane_sedes_educativas_municipio` de Chía (25175), página 2 de
50 en 50: 50 rasgos con solo `properties.elemento` y sus atributos en `datos.elementos`; `datos.total` = 135.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp import hub as h
from geo_copilot.platform.mcp.capa_rt1 import (
    marca_rt1,
    nombre_unico,
    total_declarado,
    unir_atributos,
)
from geo_copilot.platform.mcp.config import McpConfig
from geo_copilot.platform.mcp.hub import McpHub
from geo_copilot.platform.mcp.referencias import _id_por_nombre

FIXTURES = Path(__file__).parent / "fixtures" / "terrnova_sedes"


def sobre(nombre: str) -> dict:
    return json.loads((FIXTURES / f"{nombre}.json").read_text(encoding="utf-8"))


class Store:
    """Workspace en memoria: guarda la colección que se le da y la devuelve tal cual."""

    def __init__(self) -> None:
        self.capas: dict[str, dict] = {}
        self.procedencias: list = []

    async def ingest_features(self, sesion, nombre, fc, *, provenance=None, **_):
        ds = f"ds_{len(self.capas):016d}"
        self.capas[ds] = fc
        self.procedencias.append(provenance)
        ref = {"id": ds, "name": nombre, "feature_count": len(fc.get("features") or []),
               "geometry_type": "Point"}
        return SimpleNamespace(model_dump=lambda mode=None: ref)

    async def to_geojson(self, sesion, ds, limit=5000):
        return self.capas[ds]


def hub_con(respuestas) -> tuple:
    """Hub con un servidor que responde, en orden, los sobres dados (o una función de los argumentos)."""
    llamadas: list[dict] = []

    class Con:
        async def call_tool(self, tool, args):
            llamadas.append(dict(args))
            sc = respuestas(args) if callable(respuestas) else respuestas[len(llamadas) - 1]
            return SimpleNamespace(content=[], isError=False, structuredContent=sc)

    cfg = McpConfig.model_validate({"servers": [{
        "id": "tn_territorio", "url": "http://x/mcp", "conformance": "G2", "trust": "trusted",
        "description": "d", "auth": {"type": "bearer", "secret_ref": "env:TN_TEST_KEY"},
        "tools": {"allow": ["*"]},
    }]}).servers[0]
    hub = McpHub(McpConfig.model_validate({"servers": []}))
    hub.conexiones = {cfg.id: Con()}
    esquema = {"type": "object", "properties": {"municipio_divipola": {"type": "string"},
                                                "pagina": {"type": "integer", "minimum": 1}}}
    est = h.EstadoTool(cfg.id, "dane_sedes_educativas_municipio", "x", True, None, "read", "h",
                       {"outputs": ["feature_collection"]}, esquema=esquema)
    return hub, cfg, est, llamadas


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    monkeypatch.setattr("geo_copilot.platform.workspace.context.store_actual", lambda: s)
    return s


@pytest.mark.asyncio
async def test_la_capa_sale_con_columnas_nombre_de_su_zona_y_marca_de_muestra(store):
    hub, cfg, est, _ = hub_con([sobre("chia_p2")])
    out = await h.ejecutar_tool(hub, cfg, est.tool, est, {"session_id": "s"},
                                {"municipio_divipola": "25175", "pagina": 2})
    assert out.success
    fc = next(iter(store.capas.values()))
    assert len(fc["features"]) == 50
    props = fc["features"][0]["properties"]
    # las columnas del popup y de la simbología: las de la fila 0 de la página
    assert props["nombre"] == sobre("chia_p2")["datos"]["elementos"][0]["nombre"]
    assert {"sector", "zona", "codigo_dane", "direccion"} <= set(props) and "elemento" not in props
    capa = out.delta["result_layer_ref"]
    assert "CHIA, CUNDINAMARCA" in capa["name"] and capa["name"].endswith("(muestra: 50 de 135)")
    # la procedencia de la capa no se rompe
    assert "DANE" in (store.procedencias[0].source_version or "")


@pytest.mark.asyncio
async def test_las_filas_no_van_dos_veces_en_la_observacion(store):
    hub, cfg, est, _ = hub_con([sobre("chia_p2")])
    out = await h.ejecutar_tool(hub, cfg, est.tool, est, {"session_id": "s"}, {"municipio_divipola": "25175"})
    obs = out.observation
    assert "RECORTADO" not in obs  # sin las 50 filas en los hechos, el resultado cabe y no se corta un JSON
    assert "50 elementos: están en la capa" in obs
    assert '"id_elemento"' not in obs.split('"hechos"')[1].split('"contenido"')[0]
    assert '"total": 135' in obs and "RURAL" in obs  # los conteos de la fuente siguen
    assert "Lista larga: van los elementos 51-100 de 135" in obs  # y su aviso
    assert out.facts["datos"]["total"] == 135 and isinstance(out.facts["datos"]["elementos"], str)


@pytest.mark.asyncio
async def test_dos_consultas_dejan_dos_capas_distintas_que_se_resuelven_por_nombre(store):
    hub, cfg, est, _ = hub_con([sobre("chia_p2"), sobre("chia_p2")])
    primera = await h.ejecutar_tool(hub, cfg, est.tool, est, {"session_id": "s"},
                                    {"municipio_divipola": "25175", "titulo_capa": "Colegios de Chía"})
    ref1 = primera.delta["result_layer_ref"]
    working = {"session_id": "s", "map_context": {"layers": [{"id": ref1["id"], "name": ref1["name"]}]}}
    segunda = await h.ejecutar_tool(hub, cfg, est.tool, est, working,
                                    {"municipio_divipola": "25175", "titulo_capa": "Colegios de Chía"})
    ref2 = segunda.delta["result_layer_ref"]
    assert ref1["name"] == "Colegios de Chía (muestra: 50 de 135)"
    assert ref2["name"] == "Colegios de Chía (muestra: 50 de 135) (2)"
    assert "esta se llama «Colegios de Chía (muestra: 50 de 135) (2)»" in segunda.observation
    mapa = {"map_context": {"layers": [{"id": r["id"], "name": r["name"]} for r in (ref1, ref2)]}}
    assert _id_por_nombre(ref1["name"], mapa) == ref1["id"]
    assert _id_por_nombre(ref2["name"], mapa) == ref2["id"]


def test_unir_atributos_respeta_lo_que_el_rasgo_ya_traia_y_los_punteros_invalidos():
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": None, "properties": {"elemento": 1, "propio": "x"}},
        {"type": "Feature", "geometry": None, "properties": {"elemento": 9}},
        {"type": "Feature", "geometry": None, "properties": {"elemento": True}}]}
    unida, n, fuera = unir_atributos(fc, [{"a": 0}, {"a": 1, "lista": [1, 2]}])
    assert n == 1 and fuera == [{"a": 0}]
    assert unida["features"][0]["properties"] == {"a": 1, "lista": "[1, 2]", "propio": "x"}
    assert unida["features"][1]["properties"] == {"elemento": 9}  # fuera de rango: como vino
    assert unida["features"][2]["properties"] == {"elemento": True}


def test_un_rasgo_que_ya_trae_su_fila_cuenta_como_unido():
    # con `geometria: true` Terrnova pone los atributos en el rasgo, en el orden de `datos.elementos`
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": None, "properties": {"a": 0, "b": "x"}},
        {"type": "Feature", "geometry": None, "properties": {"a": 7}}]}
    unida, n, fuera = unir_atributos(fc, [{"a": 0, "b": "x"}, {"a": 1}])
    assert n == 1 and fuera == [{"a": 1}] and unida["features"] == fc["features"]  # el segundo no es su fila: no cuenta


def test_total_y_marca_salen_del_sobre():
    s = sobre("chia_p2")
    assert total_declarado(s) == 135
    assert marca_rt1(s, 50) == "(muestra: 50 de 135)"
    assert marca_rt1(s, 135) is None and marca_rt1(s, 0) is None
    sin_total = {"contrato": "rt/1", "procedencia": [{"completitud": {"vistos": 100, "total": 190}}]}
    assert marca_rt1(sin_total, 100) == "(muestra: 100 de 190)"
    assert total_declarado({"datos": {"total": 5}}) is None  # sin contrato rt/1 no se lee


def test_nombre_unico_cuenta_hasta_el_primero_libre():
    assert nombre_unico("Sedes", set()) == "Sedes"
    assert nombre_unico("Sedes", {"sedes", "sedes (2)"}) == "Sedes (3)"
