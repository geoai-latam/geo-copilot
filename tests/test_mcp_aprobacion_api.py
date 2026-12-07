"""PR 9: `GET /connections/{srv}/changes` y `POST /connections/{srv}/approve` (en bloque) + la CLI `--todas`.

Lo que se prueba es el contrato: el diff llega con la huella vista, aprobar lo visto reactiva todo
de una, el 409 cierra la carrera entre ver y aprobar, y una organización no decide por la plataforma
(403) ni ve los servidores de otra (404).
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from geo_copilot.api.app import create_app
from geo_copilot.api.auth import require_principal
from geo_copilot.platform.identidad.principal import Principal, fijar_principal
from geo_copilot.platform.mcp import aprobar
from geo_copilot.platform.mcp import hub as hub_mod
from geo_copilot.platform.mcp.pins import MemoryPinStore
from tests.test_mcp_aprobacion_bloque import DUMP, SID, _Con, _hub, _limpiar, _tools

PLAT = Principal(sub="pia", org_id="plataforma", roles=frozenset({"admin"}), nombre="Pía")
DIEGO = Principal(sub="diego", org_id="beta", roles=frozenset({"admin"}), nombre="Diego")
ANA = Principal(sub="ana", org_id="plataforma", roles=frozenset({"analyst"}), nombre="Ana")


@pytest.fixture
async def api(monkeypatch):
    from geo_copilot.core.config import get_settings

    monkeypatch.setattr(get_settings(), "org_plataforma", "plataforma")
    tn = _Con(SID, _tools("antes"))
    hub = _hub(tn)
    await hub.refrescar()
    tn.tools = _tools("ahora")
    await hub.refrescar()
    monkeypatch.setattr(hub_mod, "_hub", hub)
    quien = {"p": PLAT}

    async def principal() -> Principal:
        fijar_principal(quien["p"])
        return quien["p"]

    app = create_app()
    app.dependency_overrides[require_principal] = principal
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield SimpleNamespace(c=c, hub=hub, tn=tn, quien=quien)


@pytest.mark.asyncio
async def test_se_ve_el_diff_y_se_aprueba_todo_con_un_clic(api):
    r = await api.c.get(f"/api/v1/connections/{SID}/changes")
    assert r.status_code == 200, r.text
    c = r.json()
    assert (c["cambiadas"], c["con_cambios_geo"]) == (9, 9)
    vistas = {f["tool"]: f["huella"] for f in c["tools"]}
    listados = api.tn.listados
    r = await api.c.post(f"/api/v1/connections/{SID}/approve", json={"huellas": vistas})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["aprobadas"]) == DUMP["cambiadas"] and r.json()["siguen_deshabilitadas"] == []
    assert api.tn.listados - listados == 1
    assert (await api.c.get(f"/api/v1/connections/{SID}/changes")).json()["tools"] == []
    estado = (await api.c.get("/api/v1/connections")).json()["servers"][0]
    assert all(t["habilitada"] and t["pendiente"] is None for t in estado["tools"])


@pytest.mark.asyncio
async def test_409_si_cambio_entre_ver_y_aprobar(api):
    vistas = {f["tool"]: f["huella"] for f in (await api.c.get(f"/api/v1/connections/{SID}/changes")).json()["tools"]}
    vistas["ant_resguardos_en_poligono"] = "v2:la-que-vi-antes"
    r = await api.c.post(f"/api/v1/connections/{SID}/approve", json={"huellas": vistas})
    assert r.status_code == 409 and r.json()["detail"]["tools"] == ["ant_resguardos_en_poligono"]
    assert not any(e.habilitada for e in api.hub.tools.values() if e.tool in DUMP["cambiadas"])


@pytest.mark.asyncio
async def test_403_otra_organizacion_no_aprueba_la_plataforma_y_404_lo_que_no_existe(api):
    api.quien["p"] = DIEGO
    assert (await api.c.get(f"/api/v1/connections/{SID}/changes")).status_code == 403
    assert (await api.c.post(f"/api/v1/connections/{SID}/approve",
                             json={"huellas": {"x": "v2:y"}})).status_code == 403
    api.quien["p"] = ANA  # misma organización pero sin rol admin
    assert (await api.c.get(f"/api/v1/connections/{SID}/changes")).status_code == 403
    api.quien["p"] = PLAT
    assert (await api.c.get("/api/v1/connections/no_existe/changes")).status_code == 404
    assert (await api.c.post(f"/api/v1/connections/{SID}/approve", json={"huellas": {}})).status_code == 422


# ---------------------------------------------------------------------------- (h) la CLI


@pytest.fixture
def cli(monkeypatch):
    pins = MemoryPinStore()
    tn = _Con(SID, _tools("antes"))
    auditadas: list[str] = []

    async def hub(_settings):
        h = _hub(tn, pins=pins)
        await h.refrescar()
        tn.tools = _tools("ahora")
        await h.refrescar()
        return h

    async def auditar(_settings, e, por):
        auditadas.append(f"{e.tool}:{por}")

    monkeypatch.setattr(aprobar, "_hub", hub)
    monkeypatch.setattr(aprobar, "_auditar", auditar)
    return SimpleNamespace(pins=pins, auditadas=auditadas)


@pytest.mark.asyncio
async def test_h_la_cli_muestra_el_diff_y_solo_aprueba_con_si(cli, capsys):
    assert await aprobar.ejecutar(["--servidor", SID, "--todas"]) == 0
    salida = capsys.readouterr().out
    assert "9 cambiada(s), 0 nueva(s), 9 con cambios GEO" in salida
    assert "GEO esquema properties.poligono.x-terrnova-max-vertices: 500 → (quitado)" in salida
    assert "No se aprobó nada" in salida and cli.auditadas == []

    assert await aprobar.ejecutar(["--servidor", SID, "--todas", "--por", "ana", "--si"]) == 0
    salida = capsys.readouterr().out
    assert "aprobadas 9" in salida and len(cli.auditadas) == 9
    assert (await cli.pins.get_doc(f"{SID}:ant_resguardos_en_poligono"))["por"] == "ana"


def test_h_todas_va_con_servidor_y_sin_tool():
    with pytest.raises(SystemExit):
        aprobar._argumentos(["--todas"])
    with pytest.raises(SystemExit):
        aprobar._argumentos(["--servidor", "s", "--tool", "t", "--todas"])
    assert aprobar._argumentos(["--servidor", "s", "--todas"]).todas
