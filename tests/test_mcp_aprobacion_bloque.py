"""PR 9 (pinning): huella v2 con `_meta.geo`, diff contra lo aprobado, aprobación en bloque y transición.

Con los `tools/list` REALES de Terrnova (familia ambiente) de antes y después del despliegue del
2026-11-29 que quitó el tope de vértices de 9 herramientas `*_en_poligono` (`maxItems: 500`,
`x-terrnova-max-vertices` y `_meta.geo.max_vertices`): la familia cambia → se ve el diff (marcado
GEO) → se aprueba con una sola llamada → se reactivan, refrescando solo ese servidor.
"""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import fakeredis
import pytest
from mcp.types import Tool

from geo_copilot.platform.capabilities import registry
from geo_copilot.platform.mcp import aprobacion
from geo_copilot.platform.mcp.aprobacion import HuellasDistintas, aprobar_en_bloque, cambios_de
from geo_copilot.platform.mcp.config import McpConfig, ServerConfig
from geo_copilot.platform.mcp.hub import EstadoTool, McpHub, MemoryPinStore
from geo_copilot.platform.mcp.pins import HUELLA_V2, RedisPinStore, huella_tool, huella_v1

DUMP = json.loads((Path(__file__).parent / "fixtures" / "terrnova_ambiente_pins.json").read_text(encoding="utf-8"))
SID = "tn_amb"


def _tools(clave: str) -> list[Tool]:
    return [Tool.model_validate(t) for t in DUMP[clave]]


def _cfg(sid: str) -> ServerConfig:
    return ServerConfig.model_validate({"id": sid, "url": "https://x.example", "tools": {"allow": ["*"]},
                                        "auth": {"type": "none"}})


class _Con:
    """Un servidor MCP de mentira que cuenta cuántas veces se le lista el catálogo."""

    def __init__(self, sid: str, tools: list) -> None:
        self.cfg, self.tools, self.listados = _cfg(sid), list(tools), 0
        self.estado, self.ultimo_error, self.info_servidor = "disponible", None, {}

    async def list_tools(self, *, forzar: bool = False) -> list:
        self.listados += 1
        return self.tools


def _hub(*cons: _Con, pins=None) -> McpHub:
    hub = McpHub(McpConfig(), pins=pins if pins is not None else MemoryPinStore())
    hub.conexiones = {c.cfg.id: c for c in cons}  # type: ignore[misc]
    return hub


@pytest.fixture(autouse=True)
def _limpiar():
    yield
    for c in list(registry().all()):
        if c.provider in (f"mcp:{SID}", "mcp:otro"):
            registry().unregister(c.tool_name)


def _tool(**extra) -> Tool:
    base = {"name": "t", "description": "hace algo", "inputSchema": {"type": "object", "properties": {}}}
    return Tool.model_validate({**base, **extra})


# ---------------------------------------------------------------------------- (a) la huella


def test_a_la_huella_cubre_meta_geo_y_no_creditos_ni_tags():
    geo = {"entrada": [{"tipo": "poligono", "argumentos": ["aoi"], "max_vertices": 500}]}
    base = _tool(_meta={"geo": geo, "terranova": {"creditos": 1}, "fastmcp": {"tags": ["a"]}})
    assert huella_tool(base).startswith(HUELLA_V2)
    otro_geo = copy.deepcopy(geo)
    del otro_geo["entrada"][0]["max_vertices"]
    assert huella_tool(_tool(_meta={"geo": otro_geo, "terranova": {"creditos": 1}})) != huella_tool(base)
    # créditos y tags cambian sin que cambie lo que la tool hace: no la apagan
    assert huella_tool(_tool(_meta={"geo": geo, "terranova": {"creditos": 30}, "fastmcp": {"tags": ["b"]}})) \
        == huella_tool(base)


@pytest.mark.asyncio
async def test_a_un_cambio_solo_de_meta_geo_apaga_la_tool():
    con = _Con(SID, [_tool(_meta={"geo": {"entrada": [{"tipo": "punto", "argumentos": ["p"]}]}})])
    hub = _hub(con)
    await hub.refrescar()
    con.tools = [_tool(_meta={"geo": {"entrada": [{"tipo": "poligono", "argumentos": ["p"]}]}})]
    await hub.refrescar()
    est = hub.tools[f"{SID}__t"]
    assert not est.habilitada and est.pin == "cambiada" and "_meta.geo" in (est.motivo or "")


# ---------------------------------------------------------------------------- (b) diff + flujo real


@pytest.mark.asyncio
async def test_b_una_familia_cambia_se_ve_el_diff_y_se_aprueba_con_un_clic():
    tn, otro = _Con(SID, _tools("antes")), _Con("otro", [_tool()])
    hub = _hub(tn, otro)
    await hub.refrescar()  # alta: lo que ofrece entonces queda aprobado (con su copia)
    assert all(e.habilitada for e in hub.tools.values())

    tn.tools = _tools("ahora")  # el despliegue de Terrnova
    await hub.refrescar()
    apagadas = sorted(e.tool for e in hub.tools.values() if not e.habilitada)
    assert apagadas == DUMP["cambiadas"] and len(apagadas) == 9
    assert all(hub.tools[f"{SID}__{n}"].habilitada for n in DUMP["iguales"])

    c = await cambios_de(hub, SID)
    assert (c["cambiadas"], c["nuevas"], c["con_cambios_geo"]) == (9, 0, 9)
    ficha = next(f for f in c["tools"] if f["tool"] == "ant_resguardos_en_poligono")
    quitados = {d["ruta"]: d for d in ficha["cambios"] if d["tipo"] == "quitado"}
    assert quitados["properties.poligono.x-terrnova-max-vertices"]["antes"] == 500
    assert quitados["properties.poligono.x-terrnova-max-vertices"]["geo"]  # argumento que lleva geometría
    assert any(d["parte"] == "geo" and d["geo"] for d in ficha["cambios"])  # `_meta.geo.max_vertices`
    assert ficha["aprobada_por"] == "primer-uso" and not ficha["sin_copia"]

    listados_tn, listados_otro = tn.listados, otro.listados
    r = await aprobar_en_bloque(hub, SID, {f["tool"]: f["huella"] for f in c["tools"]}, por="ana")
    assert r["aprobadas"] == DUMP["cambiadas"] and r["siguen_deshabilitadas"] == []
    assert all(registry().get(f"{SID}__{n}") is not None for n in DUMP["cambiadas"])
    # un solo refresco, y solo del servidor afectado
    assert (tn.listados - listados_tn, otro.listados - listados_otro) == (1, 0)
    assert (await hub.pins.get_doc(f"{SID}:ant_resguardos_en_poligono"))["por"] == "ana"


@pytest.mark.asyncio
async def test_c_si_cambio_entre_ver_y_aprobar_no_se_aprueba_nada():
    con = _Con(SID, [_tool(name="a"), _tool(name="b")])
    hub = _hub(con)
    await hub.refrescar()
    con.tools = [_tool(name="a", description="otra"), _tool(name="b", description="otra")]
    await hub.refrescar()
    vistas = {f["tool"]: f["huella"] for f in (await cambios_de(hub, SID))["tools"]}
    con.tools = [_tool(name="a", description="otra"), _tool(name="b", description="y otra más")]
    await hub.refrescar()  # la revalidación de fondo ve el segundo cambio
    with pytest.raises(HuellasDistintas) as exc:
        await aprobar_en_bloque(hub, SID, vistas, por="ana")
    assert exc.value.tools == ["b"]
    assert not hub.tools[f"{SID}__a"].habilitada  # todas o ninguna
    with pytest.raises(HuellasDistintas):
        await aprobar_en_bloque(hub, SID, {"no_existe": "v2:x"}, por="ana")


@pytest.mark.asyncio
async def test_c_una_tool_nueva_se_ve_como_nueva_y_se_aprueba_en_bloque():
    con = _Con(SID, [_tool(name="a")])
    hub = _hub(con)
    await hub.refrescar()
    con.tools.append(_tool(name="nueva", description="la nueva"))
    await hub.refrescar()
    c = await cambios_de(hub, SID)
    assert (c["nuevas"], c["cambiadas"]) == (1, 0) and c["tools"][0]["descripcion"] == "la nueva"
    await aprobar_en_bloque(hub, SID, {"nueva": c["tools"][0]["huella"]}, por="ana")
    assert hub.tools[f"{SID}__nueva"].habilitada


# ---------------------------------------------------------------------------- (e) el prompt


def test_e_el_prompt_da_conteos_y_frases_distintas_sin_cientos_de_nombres():
    con = _Con(SID, [])
    hub = _hub(con)

    def est(i: int, pin: str | None) -> EstadoTool:
        return EstadoTool(SID, f"t{i:03d}", f"{SID}__t{i:03d}", False, "x", "read", "h", pin=pin)
    hub.tools = {e.nombre_llm: e for e in [est(i, "cambiada") for i in range(480)]
                 + [est(i, "nueva") for i in range(480, 490)] + [est(i, None) for i in range(490, 492)]}
    texto = hub.resumen_prompt()
    assert "480 deshabilitada(s)" in texto and "cambiaron desde que se aprobaron" in texto
    assert "10 nueva(s) sin aprobar" in texto and "después de su alta" in texto
    assert "2 deshabilitada(s) por otro motivo" in texto
    assert "y 475 más" in texto and "t479" not in texto
    assert len(texto) < 1200


# ---------------------------------------------------------------------------- (f)+(g) Redis y transición


@pytest.mark.asyncio
async def test_f_redis_guarda_la_huella_quien_y_la_copia():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    pins = RedisPinStore(cliente=r)
    await pins.set("s:t", "v2:abc", por="ana", doc={"d": "x"})
    assert await r.get("mcp:pin:s:t") == "v2:abc"  # la clave de siempre
    reg = await pins.get_doc("s:t")
    assert reg["por"] == "ana" and reg["doc"] == {"d": "x"} and reg["en"]
    assert await pins.get_doc("s:otra") is None


@pytest.mark.asyncio
async def test_g_los_pins_viejos_se_re_fijan_en_silencio_y_no_apagan_nada(caplog):
    """Redis sembrado con la huella de ANTES del PR 9: el primer arranque no apaga ninguna."""
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    antes = _tools("antes")
    for t in antes:
        await r.set(f"mcp:pin:{SID}:{t.name}", huella_v1(t))
    await r.set(f"mcp:pin:{SID}:__servidor_conocido__", "1")
    tn = _Con(SID, antes)
    hub = _hub(tn, pins=RedisPinStore(cliente=r))
    caplog.set_level("INFO", logger="geo_copilot.platform.mcp.hub")
    await hub.refrescar()
    assert all(e.habilitada for e in hub.tools.values()) and len(hub.tools) == len(antes)
    assert all(h.startswith(HUELLA_V2) for h in [await r.get(f"mcp:pin:{SID}:{t.name}") for t in antes])
    reg = json.loads(await r.get(f"mcp:pin:{SID}:{antes[0].name}:doc"))
    assert reg["por"] == aprobacion.POR_MIGRACION and reg["doc"]["g"] == antes[0].meta["geo"]
    assert f"{len(antes)} pin(s) de antes del PR 9 re-fijados" in caplog.text
    # y tras migrar, el despliegue nuevo ya se ve con su diff
    tn.tools = _tools("ahora")
    await hub.refrescar()
    c = await cambios_de(hub, SID)
    assert c["cambiadas"] == 9 and all(f["cambios"] and not f["sin_copia"] for f in c["tools"])


@pytest.mark.asyncio
async def test_g_un_pin_viejo_que_si_cambio_queda_apagado_y_sin_copia():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    for t in _tools("antes"):
        await r.set(f"mcp:pin:{SID}:{t.name}", huella_v1(t))  # aprobado ANTES del despliegue
    hub = _hub(_Con(SID, _tools("ahora")), pins=RedisPinStore(cliente=r))
    await hub.refrescar()  # el primer arranque ya ve el despliegue nuevo
    assert sorted(e.tool for e in hub.tools.values() if not e.habilitada) == DUMP["cambiadas"]
    c = await cambios_de(hub, SID)
    assert all(f["sin_copia"] and f["descripcion"] for f in c["tools"])
    await aprobar_en_bloque(hub, SID, {f["tool"]: f["huella"] for f in c["tools"]}, por="ana")
    assert all(e.habilitada for e in hub.tools.values())


def test_g_la_migracion_0003_anade_la_copia_a_plataforma_pins():
    from alembic.script import ScriptDirectory

    from geo_copilot import migraciones

    rev = ScriptDirectory.from_config(migraciones._config("postgresql+psycopg://x@y/z")).get_revision("head")
    assert rev.revision == "0003_pins_aprobado" and rev.down_revision == "0002_plataforma_f6"
    assert "ALTER TABLE plataforma.pins ADD COLUMN IF NOT EXISTS aprobado jsonb" in rev.module.SQL
    assert migraciones.init_db_sin_revision() == []


@pytest.mark.asyncio
async def test_g_la_aprobacion_concurrente_de_dos_workers_es_idempotente():
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    for t in _tools("antes"):
        await r.set(f"mcp:pin:{SID}:{t.name}", huella_v1(t))
    hubs = [_hub(_Con(SID, _tools("antes")), pins=RedisPinStore(cliente=r)) for _ in range(2)]
    await asyncio.gather(*(h.refrescar() for h in hubs))
    assert all(e.habilitada for h in hubs for e in h.tools.values())
