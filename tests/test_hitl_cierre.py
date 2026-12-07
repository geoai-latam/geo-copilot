"""El panel de aprobación se cierra cuando la solicitud deja de esperar respuesta.

Medido en el navegador (2026-11-29): una solicitud SQL expiró a los 300 s, el turno siguió, pero el
modal quedó abierto y sin poder cerrarse — aprobar daba 404 y el panel decía «revisa tu conexión».
Ahora el backend avisa del cierre por el mismo canal que abrió la solicitud, y el POST tardío
responde 410 con el motivo en vez de un 404 genérico.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from geo_copilot.api.app import app
from geo_copilot.api.dependencies import get_app_state
from geo_copilot.api.ws_mensajes import WSMessageType
from geo_copilot.security.hitl import HITLActionType, HITLManager, HITLStatus


def _pedir(manager: HITLManager, sesion: str = "s-cierre") -> asyncio.Task:
    return asyncio.create_task(manager.request_approval(
        action_type=HITLActionType.SQL_EXECUTION, title="Ejecutar Consulta SQL",
        description="consulta", details={"sql": "SELECT 1"}, session_id=sesion))


async def _id_pendiente(manager: HITLManager) -> str:
    for _ in range(100):
        await asyncio.sleep(0.01)
        if pendientes := manager.get_pending_requests():
            return pendientes[0].id
    raise AssertionError("la solicitud no se registró")


@pytest.mark.asyncio
async def test_al_expirar_avisa_el_cierre_a_la_sesion_por_su_canal():
    abiertas: list[tuple[str, dict]] = []
    cerradas: list[tuple[str, dict]] = []

    async def abrir(sesion: str, datos: dict) -> None:
        abiertas.append((sesion, datos))

    async def cerrar(sesion: str, datos: dict) -> None:
        cerradas.append((sesion, datos))

    manager = HITLManager(timeout=0.2, notification_callback=abrir)
    manager.set_cierre_callback(cerrar)
    respuesta = await manager.request_approval(
        action_type=HITLActionType.SQL_EXECUTION, title="Ejecutar Consulta SQL",
        description="consulta", details={"sql": "SELECT 1"}, session_id="s-exp")

    assert respuesta.status == HITLStatus.EXPIRED
    assert len(abiertas) == 1
    id_ = abiertas[0][1]["approval_id"]
    assert cerradas == [("s-exp", {"approval_id": id_, "status": "expired", "turno_id": None})]
    assert manager.cerrada(id_) == ("s-exp", "expired")


@pytest.mark.asyncio
async def test_respondida_o_detenida_tambien_avisa_el_cierre():
    cerradas: list[dict] = []

    async def cerrar(_sesion: str, datos: dict) -> None:
        cerradas.append(datos)

    manager = HITLManager(timeout=5)
    manager.set_cierre_callback(cerrar)

    tarea = _pedir(manager)
    id_ = await _id_pendiente(manager)
    assert await manager.approve(id_)
    assert (await tarea).status == HITLStatus.APPROVED
    assert cerradas[-1]["approval_id"] == id_ and cerradas[-1]["status"] == "approved"

    tarea = _pedir(manager)  # «Detener»: el turno se cancela mientras espera
    id_ = await _id_pendiente(manager)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert cerradas[-1] == {"approval_id": id_, "status": "cancelled", "turno_id": None}


@pytest.mark.asyncio
async def test_un_fallo_del_aviso_de_cierre_no_cambia_la_decision():
    async def roto(_sesion: str, _datos: dict) -> None:
        raise RuntimeError("socket caído")

    manager = HITLManager(timeout=0.1)
    manager.set_cierre_callback(roto)
    respuesta = await manager.request_approval(
        action_type=HITLActionType.SQL_EXECUTION, title="t", description="d", session_id="s")
    assert respuesta.status == HITLStatus.EXPIRED


@pytest.mark.asyncio
async def test_la_app_cablea_el_cierre_al_websocket(monkeypatch):
    from geo_copilot.api import websocket

    enviados: list = []

    async def enviar(sesion, mensaje):
        enviados.append((sesion, mensaje))
        return True

    monkeypatch.setattr(websocket.connection_manager, "send_message", enviar)
    from geo_copilot.api.dependencies import hitl_websocket_cierre

    await hitl_websocket_cierre("s1", {"approval_id": "a1", "status": "expired"})
    assert enviados[0][0] == "s1"
    assert enviados[0][1].type == WSMessageType.APPROVAL_CLOSED
    assert enviados[0][1].data == {"approval_id": "a1", "status": "expired"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.mark.asyncio
async def test_aprobar_una_expirada_responde_410_y_lo_dice(client):
    manager = get_app_state().hitl_manager
    assert manager is not None
    previo = manager.timeout
    manager.timeout = 0.2
    try:
        tarea = _pedir(manager, "s-410")
        id_ = await _id_pendiente(manager)
        assert (await tarea).status == HITLStatus.EXPIRED
    finally:
        manager.timeout = previo

    resp = client.post(f"/api/v1/approval/{id_}", json={"action": "approve", "session_id": "s-410"})
    assert resp.status_code == 410, resp.json()
    assert "expiró" in resp.json()["detail"]
    assert resp.headers["X-Approval-Status"] == "expired"

    # de otra sesión no se confirma nada: 404 como a un id que no existe
    ajena = client.post(f"/api/v1/approval/{id_}", json={"action": "reject", "session_id": "intruso"})
    assert ajena.status_code == 404
