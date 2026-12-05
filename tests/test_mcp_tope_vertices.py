"""Un servicio que rechaza la geometría por su número de vértices: lo que ve el agente.

Navegador 2026-11-03: Terranova topa el polígono en 500 vértices y el agente, en vez de simplificar
lo mínimo con `ws_simplify` y decirlo, se detenía a pedirle permiso al usuario. El error no decía
qué capa ni cuántos vértices había mandado el núcleo: el LLM no tenía el hecho para ajustarlo.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp.config import McpConfig
from geo_copilot.platform.mcp.ejecucion import ejecutar_tool
from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

_ESQUEMA = {"type": "object", "properties": {"poligono": {"type": "object"}}}
_GEO = {"inputs": {"poligono": {"accepts": ["geojson_geometry"], "types": ["Polygon"]}}}


def _circulo(n: int) -> list[list[float]]:
    anillo = [
        [-73.97 + 0.05 * math.cos(2 * math.pi * i / n), 4.87 + 0.05 * math.sin(2 * math.pi * i / n)]
        for i in range(n)
    ]
    return [anillo + [anillo[0]]]


def _working(n: int) -> dict:
    capa = {
        "data": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": {"type": "Polygon", "coordinates": _circulo(n)},
                }
            ],
        }
    }
    return {
        "session_id": "s",
        "map_layers": {"ds_1": capa},
        "map_context": {"layers": [{"id": "ds_1", "name": "La Calera"}]},
    }


def _hub_que_responde(estructura: dict) -> tuple[McpHub, object, list[dict]]:
    recibidos: list[dict] = []

    class Con:
        async def call_tool(self, tool, args):
            recibidos.append(args)
            return SimpleNamespace(content=[], isError=False, structuredContent=estructura)

    cfg = McpConfig.model_validate(
        {
            "servers": [
                {
                    "id": "tn_ambiente",
                    "url": "http://x/mcp",
                    "conformance": "G1",
                    "description": "Ambiente.",
                    "auth": {"type": "none"},
                    "tools": {"allow": ["*"]},
                }
            ]
        }
    ).servers[0]
    hub = McpHub(McpConfig.model_validate({"servers": []}))
    hub.conexiones = {cfg.id: Con()}
    return hub, cfg, recibidos


@pytest.mark.asyncio
async def test_si_el_servicio_rechaza_la_geometria_el_agente_sabe_cual_mando_y_de_cuantos_vertices():
    hub, cfg, recibidos = _hub_que_responde(
        {"error": "el polígono excede el tope de 500 vértices", "codigo": "parametro_invalido"}
    )
    est = EstadoTool(
        cfg.id,
        "pnn_en_poligono",
        f"{cfg.id}__pnn_en_poligono",
        True,
        None,
        "read",
        "h",
        _GEO,
        esquema=_ESQUEMA,
    )
    out = await ejecutar_tool(hub, cfg, "pnn_en_poligono", est, _working(800), {"poligono": "ds_1"})
    assert out.success is False
    enviados = sum(len(anillo) for anillo in recibidos[0]["poligono"]["coordinates"])
    # el hecho para ajustar la llamada: qué capa fue y cuántos vértices llevaba lo que se mandó
    assert "la capa «La Calera»" in out.observation
    assert f"Polygon de {enviados} vértices" in out.observation
    assert "excede el tope de 500" in out.observation


@pytest.mark.asyncio
async def test_con_exito_tambien_dice_la_zona_y_sus_vertices():
    hub, cfg, recibidos = _hub_que_responde({"contrato": "rt/1", "estado": "ok", "datos": []})
    est = EstadoTool(
        cfg.id,
        "pnn_en_poligono",
        f"{cfg.id}__pnn_en_poligono",
        True,
        None,
        "read",
        "h",
        _GEO,
        esquema=_ESQUEMA,
    )
    out = await ejecutar_tool(hub, cfg, "pnn_en_poligono", est, _working(40), {"poligono": "ds_1"})
    assert out.success is True
    enviados = sum(len(anillo) for anillo in recibidos[0]["poligono"]["coordinates"])
    assert (
        f"zona usada: `poligono` = la capa «La Calera» (Polygon de {enviados} vértices y 0,100° de lado)"
        in out.observation
    )


def test_un_punto_no_lleva_cuenta_de_vertices():
    from geo_copilot.platform.mcp.ejecucion import _tamano

    assert _tamano({"type": "Point", "coordinates": [-74.0, 4.6]}) == ""
    assert _tamano([-74.1, 4.5, -74.0, 4.6]) == ""  # bbox: lo dice _solo_su_rectangulo
    assert _tamano({"type": "Polygon", "coordinates": _circulo(4)}) == " (Polygon de 5 vértices y 0,100° de lado)"


@pytest.mark.asyncio
async def test_con_la_fuente_caida_no_se_alarga_el_error():
    hub, cfg, _ = _hub_que_responde({"error": "la fuente no responde", "codigo": "fuente_no_disponible"})
    est = EstadoTool(cfg.id, "pnn_en_poligono", f"{cfg.id}__pnn_en_poligono", True, None, "read", "h",
                     _GEO, esquema=_ESQUEMA)
    out = await ejecutar_tool(hub, cfg, "pnn_en_poligono", est, _working(40), {"poligono": "ds_1"})
    assert out.degraded_code == "fuente_no_disponible"
    assert "zona usada" not in out.observation
