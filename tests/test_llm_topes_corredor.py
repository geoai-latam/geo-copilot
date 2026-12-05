"""Con los topes de Terrnova aplicados ANTES de llamar, el agente ajusta la zona sin cobrar rechazos, y una
línea dibujada llega como corredor con su ancho (LLM REAL).

Plan cliente Terrnova, PR 5 (2026-11-29): «áreas protegidas que toca La Calera» mandaba los 3.834
vértices del límite y volvía `zona_demasiado_grande`. Las herramientas son las REALES de `tools/list`
(fixture, sin red) construidas como el hub; la llamada pasa por el `ejecutar_tool` real (resolución de
la referencia, topes, zona usada) contra un servidor falso que responde como Terrnova ante sus topes.

Ejecutar: pytest -m llm tests/test_llm_topes_corredor.py -s
"""
from __future__ import annotations

import copy
import dataclasses
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import get_real_llm_or_skip

pytestmark = pytest.mark.llm

FIXTURE = Path(__file__).with_name("fixtures") / "terrnova_tools_list.json"
CALERA, SIMPLE, VIA = "ds_lacalera", "ds_simple01", "ds_via0001"


def _circulo(n: int, radio: float = 0.1) -> dict:
    anillo = [[-73.9 + radio * math.cos(2 * math.pi * i / n), 4.75 + radio * math.sin(2 * math.pi * i / n)]
              for i in range(n)]
    return {"type": "Polygon", "coordinates": [anillo + [anillo[0]]]}


def _fc(geom: dict) -> dict:
    return {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": geom}]}


def _capa(id_: str, nombre: str, tipo: str, **extra) -> dict:
    return {"id": id_, "name": nombre, "kind": "vector-geojson", "geometry_type": tipo, "feature_count": 1,
            "dataset_id": id_, "fields": [], "visible": True, "opacity": 1, **extra}


LINEA = {"type": "LineString", "coordinates": [[-73.93, 4.74], [-73.88, 4.77]]}
CASOS = {
    "calera": {
        "familia": "ambiente", "fuente": "pnn.runap",
        "tools": ("pnn_areas_protegidas_en_poligono", "pnn_areas_protegidas_en_zona",
                  "pnn_areas_protegidas_en_punto"),
        "pedido": "¿qué áreas protegidas toca el municipio de La Calera?",
        "mapa": {"layers": [_capa(CALERA, "La Calera", "Polygon", is_active=True)]},
        "capas": {CALERA: _fc(_circulo(3833))},
        "hallado": {"nombre": "Reserva Forestal Protectora Bosque Oriental de Bogotá"},
    },
    "via": {
        "familia": "territorio", "fuente": "igac.agrologia",
        "tools": ("igac_capacidad_uso_en_poligono", "igac_capacidad_uso_en_punto"),
        "pedido": "¿qué capacidad de uso tiene el suelo a 500 m de esta vía que dibujé?",
        "mapa": {"layers": [_capa(VIA, "Línea 1", "LineString", is_active=True,
                                  origin={"capability": "user.sketch", "arguments": {"geometria": "LineString"}})],
                 "acciones": [{"op": "add_layer", "layer_id": VIA, "layer_name": "Línea 1",
                               "args": {"dibujo": "LineString"}, "at": "2026-11-29T10:00:00Z", "author": "user",
                               "undone": False}]},
        "capas": {VIA: _fc(LINEA)},
        "hallado": {"unidad_capacidad": "4p", "area_ha": 61.2},
    },
}


def _como_terrnova(recibidos: list, rechazos: list, hallado: dict):
    """Responde como Terrnova: `zona_demasiado_grande` si se pasa de 500 vértices o de 1° de lado."""
    from shapely.geometry import shape

    from geo_copilot.platform.mcp.topes import lados, vertices

    class Con:
        async def call_tool(self, tool, args):
            recibidos.append((tool, copy.deepcopy(args)))
            nombre = "poligono" if args.get("poligono") else "corredor"
            geom = json.loads(json.dumps(args.get(nombre) or {}))
            if not geom:
                return SimpleNamespace(content=[], isError=True, structuredContent={"code": "parametro_invalido"})
            ancho = args.get("ancho_m") if nombre == "corredor" else None
            if vertices(geom["coordinates"]) > 500 or max(lados(geom, ancho)) > 1 or not shape(geom).is_valid:
                rechazos.append(tool)
                return SimpleNamespace(content=[SimpleNamespace(text="zona_demasiado_grande")], isError=True,
                                       structuredContent={"code": "zona_demasiado_grande"})
            return SimpleNamespace(content=[], isError=False, structuredContent={
                "contrato": "rt/1", "estado": "encontrado", "datos": {"elementos": [hallado]}})

    return Con()


@pytest.fixture
def caso(request):
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import ToolOutcome, registry
    from geo_copilot.platform.mcp.config import McpConfig
    from geo_copilot.platform.mcp.dialecto import ficha_de_fuente, geo_de_servidor
    from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

    c = copy.deepcopy(CASOS[request.param])
    ensure_core()
    servidor = f"tn_{c['familia']}"
    cfg = McpConfig.model_validate({"servers": [{"id": servidor, "url": "http://x/mcp", "conformance": "G1",
                                                 "description": c["familia"], "auth": {"type": "none"},
                                                 "tools": {"allow": ["*"]}}]}).servers[0]
    hub = McpHub(McpConfig.model_validate({"servers": []}))
    c["recibidos"], c["rechazos"] = [], []
    hub.conexiones = {servidor: _como_terrnova(c["recibidos"], c["rechazos"], c["hallado"])}
    todas = {t["name"]: t for t in json.loads(FIXTURE.read_text(encoding="utf-8"))}
    for nombre in c["tools"]:
        t = todas[nombre]
        meta = {**t["_meta"], "terranova": {"fuente": c["fuente"]}}
        est = EstadoTool(servidor, nombre, f"{servidor}__{nombre}", True, None, "read", "x",
                         geo_de_servidor(meta["geo"], t["inputSchema"]), esquema=t["inputSchema"],
                         **ficha_de_fuente(meta))
        tool = SimpleNamespace(name=nombre, inputSchema=t["inputSchema"], description=t.get("description") or nombre)
        cap = McpHub._capacidad(SimpleNamespace(), SimpleNamespace(id=servidor, conformance="G1"), tool, est)
        registry().register(dataclasses.replace(cap, executor=AsyncMock(return_value=ToolOutcome("x", success=True))),
                            replace=True)
        hub.tools[est.nombre_llm] = est
    c.update(hub=hub, cfg=cfg, working={"session_id": "s", "map_context": c["mapa"],
                                        "map_layers": {k: {"data": v} for k, v in c["capas"].items()}})
    yield c
    for n in hub.tools:
        registry().unregister(n)


def _simplificar(c: dict, args: dict):
    from geo_copilot.platform.capabilities import ToolOutcome

    c["mapa"]["layers"].append(_capa(SIMPLE, "La Calera (simplificada)", "Polygon"))
    c["working"]["map_layers"][SIMPLE] = {"data": _fc(_circulo(487))}
    tope = int(args.get("max_vertices") or 0)
    return ToolOutcome(json.dumps({"hechos": {"tolerancia_m": 14.2, "vertices_antes": 3834, "vertices_despues": 488,
                                              "max_vertices": tope, "cambio_area_pct": -0.21},
                                   "nuevo_dataset": {"id": SIMPLE, "nombre": "La Calera (simplificada)"}}),
                       success=True)


def _espia(c: dict, llamadas: list):
    from geo_copilot.platform.capabilities import ToolOutcome
    from geo_copilot.platform.mcp.ejecucion import ejecutar_tool

    async def espia(g, w, name, args):
        llamadas.append((name, dict(args or {})))
        if (est := c["hub"].tools.get(name)) is not None:
            out = await ejecutar_tool(c["hub"], c["cfg"], est.tool, est, c["working"], dict(args or {}))
            llamadas.append(("->", out.observation[:600]))
            return out
        if name == "ws_simplify" and int((args or {}).get("max_vertices") or 10**9) <= 500:
            return _simplificar(c, args)
        return ToolOutcome(f"{name}: no aplica en esta prueba", success=False)

    return espia


async def _correr(c: dict, monkeypatch) -> tuple[list, str]:
    from geo_copilot.orchestrator import capabilities_espaciales as ce
    from geo_copilot.orchestrator.nodes import agent_loop

    monkeypatch.setattr(ce, "store_actual", lambda: SimpleNamespace(list_datasets=AsyncMock(return_value=[])))
    llamadas: list = []
    monkeypatch.setattr(agent_loop, "dispatch_tool", _espia(c, llamadas))
    graph = SimpleNamespace(llm=await get_real_llm_or_skip(), agent_metrics=None, hitl_manager=None)
    ajustes = MagicMock(react_max_reflections=0, react_max_tool_calls=6, react_token_budget=0, mcp_tools_umbral=25)
    hub = SimpleNamespace(resumen_prompt=lambda: f"SERVICIOS MCP CONECTADOS:\n  - {c['cfg'].id} (disponible): "
                          "fuentes oficiales de Colombia")
    with patch.object(agent_loop, "get_settings", return_value=ajustes), \
            patch("geo_copilot.platform.mcp.hub.hub_actual", return_value=hub):
        out = await agent_loop.run(graph, {"query": c["pedido"], "session_id": "s", "map_context": c["mapa"]})
    respuesta = str(out.get("final_response") or "")
    print(f"\n[{c['pedido']}]\n  {json.dumps(llamadas, ensure_ascii=False, default=str)[:4000]}\n  -> {respuesta!r}")
    return llamadas, respuesta


@pytest.mark.asyncio
@pytest.mark.parametrize("caso", ["calera"], indirect=True)
async def test_areas_protegidas_de_la_calera_sin_zona_demasiado_grande(caso, monkeypatch):
    llamadas, respuesta = await _correr(caso, monkeypatch)
    assert caso["rechazos"] == [], caso["rechazos"]  # ningún `zona_demasiado_grande` cobrado
    assert caso["recibidos"], llamadas  # y sí llegó a consultar la fuente
    assert all(len(json.dumps(a)) < 60_000 for _, a in caso["recibidos"])
    assert "Bosque Oriental" in respuesta, respuesta


@pytest.mark.asyncio
@pytest.mark.parametrize("caso", ["via"], indirect=True)
async def test_capacidad_de_uso_a_500_m_de_la_via_dibujada(caso, monkeypatch):
    llamadas, respuesta = await _correr(caso, monkeypatch)
    corredores = [a for t, a in caso["recibidos"] if t == "igac_capacidad_uso_en_poligono" and a.get("corredor")]
    assert corredores, (llamadas, caso["recibidos"])
    assert json.loads(json.dumps(corredores[0]["corredor"])) == LINEA  # la línea dibujada, como LineString
    assert corredores[0]["ancho_m"] == 1000  # «a 500 m» es el ancho TOTAL de 1000
    assert "4p" in respuesta or "clase 4" in respuesta.lower(), respuesta
