"""Un lugar NOMBRADO se geocodifica, no se pide dibujar (navegador 2026-11-03, Terrnova).

«Áreas protegidas en Chía» con el mapa vacío: las herramientas `*_en_poligono` piden una referencia de
capa, y las que se listaban eran todas del mapa (la única que podía dar un polígono era `dibujo`). El
agente pasaba «Chía», se le rechazaba sin decirle que un nombre se convierte en capa, y le pedía al
usuario dibujar el área. Aquí: lo que el agente recibe en cada punto de decisión le da ese camino.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from geo_copilot.platform.mcp.hub import _esquema_con_referencias, _resolver_geo, geo_inferido
from geo_copilot.platform.mcp.referencias import LUGAR_NOMBRADO

#: El argumento `poligono` como lo declara un servicio rt/1 (GeoJSON Polygon, sin `_meta.geo`).
_ESQUEMA = {
    "type": "object",
    "properties": {
        "poligono": {
            "type": "object",
            "required": ["type", "coordinates"],
            "properties": {"type": {"const": "Polygon"}, "coordinates": {"type": "array"}},
        },
        "pagina": {"type": "integer"},
    },
}


def _tool() -> SimpleNamespace:
    return SimpleNamespace(geo=geo_inferido(_ESQUEMA))


@pytest.mark.asyncio
async def test_un_nombre_de_lugar_como_zona_no_se_ejecuta_y_se_dice_como_traerlo():
    args, problema = await _resolver_geo(
        _tool(), {"map_context": {}}, {"poligono": "Chía, Cundinamarca"}
    )
    assert args == {"poligono": "Chía, Cundinamarca"}  # nada inventado: no salió geometría
    assert problema is not None and LUGAR_NOMBRADO in problema
    # con el mapa vacío no hay `dibujo` que ofrecer: la salida no es pedirle al usuario un área
    assert "`dibujo`" not in problema


@pytest.mark.asyncio
async def test_la_ref_de_un_candidato_conserva_su_pista_concreta():
    _, problema = await _resolver_geo(_tool(), {"map_context": {}}, {"poligono": "R10687625"})
    assert problema is not None and 'lugares_limite(ref="R10687625")' in problema
    assert LUGAR_NOMBRADO not in problema  # una sola indicación, la más precisa


def test_el_argumento_geo_que_ve_el_llm_ofrece_geocodificar_el_lugar():
    geo = geo_inferido(_ESQUEMA)
    visto = _esquema_con_referencias(_ESQUEMA, geo["inputs"])
    assert LUGAR_NOMBRADO in visto["properties"]["poligono"]["description"]


def test_las_operaciones_del_workspace_tambien_lo_ofrecen():
    from geo_copilot.orchestrator.capabilities_espaciales import _DATASET

    assert LUGAR_NOMBRADO in _DATASET["description"]


def test_una_aclaracion_del_router_no_convierte_un_lugar_nombrado_en_un_pedido_al_mapa():
    from geo_copilot.orchestrator.nodes.bucle_react import _pedido

    pedido = _pedido(
        {"intent": "clarify", "final_response": "¿Puedes dibujar el área en el mapa?"},
        "áreas protegidas en Chía",
    )
    assert "NOMBRÓ ya es el DÓNDE" in pedido
    # sigue pudiendo pedirlo en el mapa cuando lo que falta sí es del mapa
    assert "request_map_input" in pedido
