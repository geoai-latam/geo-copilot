"""imagery-mcp: pares antes/después de un hito (`imagery_find_pairs`) y `imagery_change` con escenas
exactas. Offline: escenas sintéticas."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from imagery_mcp import engine, pares, tools_pares
from imagery_mcp.config import Limits
from imagery_mcp.providers import BandScaling, Scene

AOI = {"type": "Polygon", "coordinates": [[[-74.1, 4.6], [-74.05, 4.6], [-74.05, 4.65], [-74.1, 4.65], [-74.1, 4.6]]]}
REFL = {"red": BandScaling(0.0001, -0.1, "asset"), "nir": BandScaling(0.0001, -0.1, "asset")}


def _s2(fecha: str, nubes: float, tesela: str = "T18NWL", orbita: str = "R025", **kw) -> Scene:
    return Scene(id=f"S2B_MSIL2A_{fecha.replace('-', '')}T152649_{orbita}_{tesela}_{fecha.replace('-', '')}T204206",
                 datetime=f"{fecha}T15:26:49Z", cloud_pct=nubes, bbox=[-75.0, 4.0, -73.0, 6.0],
                 red_href="r", nir_href="n", provider="test", scaling=kw.get("scaling", REFL))


class _Proveedor:
    def __init__(self, escenas):
        self.escenas, self.busquedas = escenas, []

    def search(self, aoi, d0, d1, nubes, limit, **kw):
        self.busquedas.append((d0, d1))
        return [s for s in self.escenas if d0 <= s.datetime[:10] <= d1 and s.cloud_pct < nubes]


def test_geometria_y_estacion():
    assert pares.geometria(_s2("2026-01-10", 5).id) == "18NWL/R025"
    assert pares.geometria("LC09_L2SP_008057_20260110_02_T1") == "WRS 008057"
    assert pares.dias_de_estacion(date(2025, 12, 28), date(2026, 1, 3)) == 6   # cruza el año
    assert pares.dias_de_estacion(date(2024, 3, 1), date(2026, 3, 1)) <= 1   # 2024 es bisiesto


def test_prefiere_misma_tesela_poca_nube_y_misma_epoca():
    escenas = [_s2("2026-03-02", 3), _s2("2026-03-05", 1, tesela="T18NXL"), _s2("2026-04-01", 15),
               _s2("2026-05-20", 2), _s2("2026-05-22", 1, tesela="T18NXL"), _s2("2026-04-20", 60)]
    r = pares.run_find_pairs(_Proveedor(escenas), AOI, "2026-04-15", Limits(), max_cloud_pct=30)
    mejor = r["pares"][0]
    assert mejor["misma_geometria"] is True
    # Las fechas más cercanas al hito ganan (menos fenología de por medio) aunque tengan algo más de nube
    assert (mejor["fecha_a"], mejor["fecha_b"]) == ("2026-04-01", "2026-05-20")
    assert r["escenas_antes"] == 3 and r["escenas_despues"] == 2   # la de 60 % de nube no entra
    assert all(p["dias_antes_del_hito"] > 0 and p["dias_despues_del_hito"] > 0 for p in r["pares"])
    assert "_puntaje" not in mejor


def test_descarta_pares_de_radiometria_distinta():
    dn = {"red": BandScaling(), "nir": BandScaling()}   # sin factor: DN crudo de antes de 04.00
    antes = _s2("2021-06-01", 2, scaling=dn)
    antes.processing_baseline = "02.14"
    despues = _s2("2023-06-01", 2)
    r = pares.run_find_pairs(_Proveedor([antes, despues]), AOI, "2022-06-01", Limits(),
                             days_before=730, days_after=730, max_cloud_pct=30)
    assert r["pares"] == [] and r["pares_descartados_por_radiometria"] == 1
    assert "radiométricamente" in r["sin_pares"]


def test_sin_escenas_despues_lo_dice():
    r = pares.run_find_pairs(_Proveedor([_s2("2026-03-02", 3)]), AOI, "2026-04-15", Limits(), max_cloud_pct=30)
    assert r["pares"] == [] and "después" in r["sin_pares"]
    tabla = tools_pares.resultado(r)["artifacts"][0]
    assert tabla["kind"] == "table" and tabla["rows"] == []


def test_fecha_y_ventanas_invalidas():
    with pytest.raises(engine.ImageryError, match="fecha"):
        pares.run_find_pairs(_Proveedor([]), AOI, "15/04/2026", Limits())
    with pytest.raises(engine.ImageryError, match="ventanas"):
        pares.run_find_pairs(_Proveedor([]), AOI, "2026-04-15", Limits(), days_before=5000)


def test_change_usa_las_escenas_pedidas(monkeypatch):
    from imagery_mcp.operaciones import _escenas_de_cambio

    a, b, intrusa = _s2("2026-03-02", 9), _s2("2026-05-20", 9), _s2("2026-05-21", 0)

    class _P(_Proveedor):
        def get_scene(self, sid, **kw):
            return next((s for s in self.escenas if s.id == sid), None)

    sa, _, sb, _ = _escenas_de_cambio(_P([a, b, intrusa]), (-74.1, 4.6, -74.05, 4.65), "2026-03-02", "2026-05-20",
                                      15, Limits(), 30, (a.id, b.id))
    assert (sa.id, sb.id) == (a.id, b.id)   # sin los ids habría elegido la intrusa (0 % de nube)
