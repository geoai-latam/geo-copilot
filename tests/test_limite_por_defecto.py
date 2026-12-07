"""Auditoría 2026-12-06: las rutas sin `@limiter.limit` propio (sesión, metadatos, identidad,
discovery, exportar) no tenían ningún límite de peticiones. Ahora una dependencia de la app les
pone uno por defecto; las decoradas conservan el suyo y la salud y las métricas quedan fuera.

(`default_limits` del `Limiter` no servía: `SlowAPIMiddleware` no encuentra el handler de las
rutas de un router incluido con FastAPI ≥0.16x, y las dejaba sin límite.)
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from geo_copilot.api import limiter as limiter_mod
from geo_copilot.api.app import create_app

_TOPE = 5


@pytest.fixture
def cliente(monkeypatch):
    # contadores en memoria y frescos: no se mezclan con otras pruebas ni con Redis
    from limits.storage import MemoryStorage
    from limits.strategies import FixedWindowRateLimiter

    almacen = MemoryStorage()
    monkeypatch.setattr(limiter_mod.limiter, "_storage", almacen)
    monkeypatch.setattr(limiter_mod.limiter, "_limiter", FixedWindowRateLimiter(almacen))
    monkeypatch.setattr(limiter_mod.get_settings(), "rate_limit_por_defecto", _TOPE)
    return TestClient(create_app())


@pytest.mark.parametrize("ruta", ["/api/v1/session/", "/api/v1/metadata/categories"])
def test_una_ruta_sin_limite_propio_da_429_al_pasar_el_defecto(cliente, ruta):
    codigos = [cliente.get(ruta).status_code for _ in range(_TOPE + 1)]
    assert 429 not in codigos[:_TOPE] and codigos[_TOPE] == 429, codigos


def test_cada_ruta_tiene_su_propia_cuenta(cliente):
    for _ in range(_TOPE):
        cliente.get("/api/v1/session/")
    assert cliente.get("/api/v1/metadata/categories").status_code != 429


def test_la_salud_no_se_limita(cliente):
    assert all(cliente.get("/health").status_code != 429 for _ in range(_TOPE + 5))
