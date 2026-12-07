"""El catálogo y la preselección con el `tools/list` REAL de Terrnova (8 familias) y el geocodificador.

Plan del cliente de Terrnova, PR 2 (2026-11-29): el tope del catálogo quitaba servidores enteros en orden
alfabético (territorio, con el catastro de Bogotá, quedaba fuera), las 4 herramientas transversales
repetidas en las 8 familias llenaban los cupos de la preselección y las descripciones de las familias del
YAML nunca llegaban al LLM. Las capacidades se arman con el MISMO `McpHub._capacidad` de producción: los
dobles con `blurb=descripción` escondían que la deduplicación nunca encontraba repetidas. Sin red.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from geo_copilot.platform.capabilities import Capability
from geo_copilot.platform.mcp import busqueda
from geo_copilot.platform.mcp.dialecto import geo_de_servidor
from geo_copilot.platform.mcp.hub import EstadoTool, McpHub

RAIZ = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures")
LUGARES = ("lugares_buscar", "lugares_limite", "lugares_en_punto")


def _yaml() -> dict[str, dict]:
    datos = yaml.safe_load((RAIZ / "config" / "mcp_servers.yaml").read_text(encoding="utf-8"))
    return {s["id"]: s for s in datos["servers"]}


def _tools_terrnova() -> list[dict]:
    """La fixture de 485 y las que Terrnova publicó después (el POT, la división de IDECA…)."""
    tools = json.loads((FIXTURES / "terrnova_tools_list.json").read_text(encoding="utf-8"))
    nuevas = json.loads((FIXTURES / "terrnova_tools_nuevas.json").read_text(encoding="utf-8"))
    return tools + nuevas


def _cap(cfg: dict, nombre: str, descripcion: str, esquema: dict, meta: dict | None) -> Capability:
    sid = cfg["id"]
    tool = SimpleNamespace(name=nombre, description=descripcion, inputSchema=esquema, meta=meta, annotations=None)
    est = EstadoTool(sid, nombre, f"{sid}__{nombre}", True, None, "read", "h",
                     geo_de_servidor((meta or {}).get("geo") or {}, esquema), esquema=esquema)
    ns = SimpleNamespace(id=sid, conformance=cfg.get("conformance", "G1"), description=cfg.get("description"),
                         siempre_visible=bool(cfg.get("siempre_visible")), adapter=None)
    return McpHub._capacidad(SimpleNamespace(org_id=None), ns, tool, est)  # type: ignore[arg-type]


def capacidades_reales() -> list[Capability]:
    cfgs = _yaml()
    caps = [_cap(cfgs[f"tn_{t['familia']}"], t["name"], t.get("description") or t["name"], t["inputSchema"],
                 t.get("_meta")) for t in _tools_terrnova()]
    vacio = {"type": "object", "properties": {"q": {"type": "string"}}}
    caps += [_cap(cfgs["lugares"], n, f"Geocodificador: {n}.", vacio, None) for n in LUGARES]
    return caps


@pytest.fixture
def reales(monkeypatch):
    caps = capacidades_reales()
    monkeypatch.setattr(busqueda, "registry", lambda: SimpleNamespace(available=lambda g: caps, all=lambda: caps))
    return caps


def test_el_catalogo_nombra_todos_los_servidores_con_su_descripcion_y_ningun_nombre_dos_veces(reales):
    cfgs = _yaml()
    texto = busqueda.catalogo(None, [], umbral=25)
    lineas = [x for x in texto.splitlines() if x.startswith("  - ")]
    servidores = {x[4:].split(" ", 1)[0] for x in lineas}
    familias = {f"tn_{t['familia']}" for t in _tools_terrnova()}
    assert len(familias) == 8 and servidores == familias | {"lugares"}
    for sid in servidores:
        total = sum(1 for c in reales if c.provider == f"mcp:{sid}")
        linea = next(x for x in lineas if x.startswith(f"  - {sid} ("))
        assert f"({total} herramientas" in linea and cfgs[sid]["description"].strip() in linea
    nombres = [n for x in lineas if " | sin activar: " in x
               for n in re.sub(r" \(\+\d+ más.*$", "", x.split(" | sin activar: ", 1)[1]).split(", ")]
    assert len(nombres) > 150 and len(nombres) == len(set(nombres))
    assert len(texto) < 6000 + 3000  # el tope es de los nombres; las líneas de servidor (9, con sus descripciones) van siempre
    # el tope se reparte: territorio (el último en orden alfabético de los grandes) tiene nombres, y uno
    # de cada fuente antes que el segundo de otra (el catastro de Bogotá y el POT se ven)
    territorio = next(x for x in lineas if x.startswith("  - tn_territorio ("))
    assert "búscalas con find_tools" in territorio
    vistos = territorio.split(" | sin activar: ", 1)[1].split(", ")
    assert {"uaecd_construcciones_lote", "pot_documentos_municipio", "ideca_division_en_punto"} <= set(vistos)
    assert "lugares_buscar" not in texto  # siempre visible: ya está entre sus herramientas


def test_divipola_de_chia_deja_una_sola_dane_divipola_buscar(reales, monkeypatch):
    monkeypatch.setattr(busqueda, "hay_demasiadas", lambda g, u: True)
    pre = busqueda.preseleccion(None, "DIVIPOLA de Chía", umbral=25, k=8)
    assert sum(1 for n in pre if n.endswith("__dane_divipola_buscar")) == 1
    assert len(pre) == len({n.split("__")[1] for n in pre})  # ninguna otra copia ocupa un cupo


@pytest.mark.asyncio
async def test_find_tools_dice_las_equivalentes(reales, monkeypatch):
    from geo_copilot.core import config

    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
        mcp_find_tools_limite=6, mcp_find_tools_max=10, mcp_tools_umbral=25))
    out = await busqueda.ejecutar_find_tools(None, {}, {"query": "código DIVIPOLA de un municipio"})
    activas = out.delta[busqueda.ACTIVADAS]
    assert sum(1 for n in activas if n.endswith("__dane_divipola_buscar")) == 1
    linea = next(x for x in out.observation.splitlines() if x.startswith("(equivalentes") and "divipola" in x)
    assert linea.count("__dane_divipola_buscar") == 8


def test_la_preseleccion_trae_las_del_catastro_de_bogota_y_la_vereda(reales, monkeypatch):
    monkeypatch.setattr(busqueda, "hay_demasiadas", lambda g, u: True)
    m2 = busqueda.preseleccion(None, "valor del m² de referencia de un predio en Bogotá", umbral=25, k=8)
    assert "tn_territorio__uaecd_valor_referencia_en_punto" in m2
    assert "tn_territorio__igac_vereda_en_punto" in busqueda.preseleccion(
        None, "¿en qué vereda queda este punto?", umbral=25, k=8)
    assert "tn_territorio__pot_vigencia_municipio" in busqueda.preseleccion(
        None, "¿cuál es el POT vigente de Chía?", umbral=25, k=8)
