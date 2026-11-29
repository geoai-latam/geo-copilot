"""`export_layer`: el agente prepara la descarga y devuelve el enlace que va en la respuesta."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from geo_copilot.orchestrator import capabilities_salidas as cs


@pytest.fixture
def entorno(monkeypatch):
    ref = SimpleNamespace(name="Cauces", feature_count=392, geometry_type="MultiLineString")

    class Store:
        async def get(self, sesion, ds):
            return ref if ds == "ds_0123456789abcdef" else None

    async def resolver(valor, working):
        return "ds_0123456789abcdef" if valor == "activa" else None

    monkeypatch.setattr(cs, "store_actual", lambda: Store())
    monkeypatch.setattr(cs._ce(), "_resolver", resolver)
    return ref


async def _correr(args):
    return await cs._exportar(None, {"session_id": "s1"}, args)


async def test_devuelve_el_enlace_exacto_con_formato_y_crs(entorno):
    r = await _correr({"dataset": "activa", "format": "shp", "crs": "EPSG:9377"})
    assert r.success
    assert "[[descarga:ds_0123456789abcdef?formato=shp&crs=EPSG:9377|Descargar «Cauces» (Shapefile (zip))]]" in r.observation
    assert "10 caracteres" in r.observation        # el aviso del Shapefile va en los hechos


async def test_kml_va_sin_crs_y_crs_malo_es_error(entorno):
    r = await _correr({"dataset": "activa", "format": "kml"})
    assert r.success and "formato=kml|" in r.observation
    r = await _correr({"dataset": "activa", "format": "gpkg", "crs": "EPSG:999999"})
    assert not r.success and "desconocido" in r.observation


async def test_capa_vacia_o_inexistente(entorno):
    entorno.feature_count = 0
    assert not (await _correr({"dataset": "activa", "format": "gpkg"})).success
    assert not (await _correr({"dataset": "otra", "format": "gpkg"})).success
    assert not (await _correr({"dataset": "activa", "format": "xlsx"})).success


def test_esta_registrada():
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import registry

    ensure_core()
    cap = registry().get("export_layer")
    assert cap is not None and cap.risk == "read"
    assert set(cap.parameters["properties"]["format"]["enum"]) == {"gpkg", "shp", "kml", "geojson", "csv", "dxf"}


def _mcp_falsas(n: int):
    from geo_copilot.platform.capabilities import Capability, ToolOutcome

    async def _ok(graph, working, args):
        return ToolOutcome("ok", success=True)

    return [Capability(
        id=f"mcp.tn{i % 5}.dato_{i}", tool_name=f"tn{i % 5}__dato_{i}",
        description=f"[Servidor externo «tn{i % 5}»] Dato oficial número {i} de un municipio.",
        parameters={"type": "object", "properties": {"municipio": {"type": "string"}}},
        executor=_ok, blurb=f"[tn{i % 5}] Dato oficial número {i}.", provider=f"mcp:tn{i % 5}",
        descripcion_cruda=f"Dato oficial número {i} de un municipio.",
    ) for i in range(n)]


@pytest.fixture
def muchas_mcp(monkeypatch):
    """El registro real con el núcleo, un workspace instalado y 40 tools MCP (más que el umbral de 25),
    como en el navegador con Terrnova conectado."""
    from geo_copilot.orchestrator.capabilities_core import ensure_core
    from geo_copilot.platform.capabilities import registry
    from geo_copilot.platform.workspace import context

    ensure_core()
    monkeypatch.setattr(context, "_store", object())
    caps = _mcp_falsas(40)
    for c in caps:
        registry().register(c, replace=True)
    yield caps
    for c in caps:
        registry().unregister(c.tool_name)


def test_el_bucle_ve_export_layer_con_muchas_tools_mcp(muchas_mcp):
    """«No hay una herramienta de exportación» (navegador, 2026-11-29): por encima del umbral el bucle
    ve el núcleo + find_tools + las activadas. export_layer es del núcleo (no MCP): se ve siempre que
    haya workspace, igual que ws_* / apply_symbology / calcular, sin depender de la preselección."""
    from geo_copilot.orchestrator.nodes import agent_loop

    nombres = {s["function"]["name"] for s in agent_loop._esquemas_del_paso(None, {})}
    assert {"export_layer", "apply_symbology", "calcular", "ws_buffer", "find_tools"} <= nombres
    assert not any(n.startswith("tn") for n in nombres)       # las MCP quedan detrás de find_tools
    assert "- export_layer: " in agent_loop._bloque_herramientas(None)


def test_export_layer_se_apaga_con_las_ws_si_no_hay_workspace(muchas_mcp, monkeypatch):
    from geo_copilot.orchestrator.nodes import agent_loop
    from geo_copilot.platform.workspace import context

    monkeypatch.setattr(context, "_store", None)
    nombres = {s["function"]["name"] for s in agent_loop._esquemas_del_paso(None, {})}
    assert "export_layer" not in nombres and "ws_buffer" not in nombres
