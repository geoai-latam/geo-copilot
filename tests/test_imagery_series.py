"""imagery-mcp: serie de tiempo de un índice (`imagery_time_series`) y lectura reducida. Offline."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "services" / "imagery_mcp"))

from imagery_mcp import engine, series, tools_series
from imagery_mcp.config import Limits
from imagery_mcp.providers import Scene
from rasterio.transform import from_origin

AOI = {"type": "Polygon", "coordinates": [[[-74.11, 4.6], [-74.09, 4.6], [-74.09, 4.62], [-74.11, 4.62], [-74.11, 4.6]]]}   # cubre los rasters falsos (600000 E, 510000 N, 18N)
_TR = from_origin(600000, 510000, 10, 10)


def _s2(fecha: str, nubes: float = 5.0, tesela: str = "T18NWL", bbox=None) -> Scene:
    f = fecha.replace("-", "")
    return Scene(id=f"S2B_MSIL2A_{f}T152649_R025_{tesela}_{f}T204206", datetime=f"{fecha}T15:26:49Z",
                 cloud_pct=nubes, bbox=bbox or [-75.0, 4.0, -73.0, 6.0], red_href="mem://red",
                 nir_href="mem://nir", provider="test", bands={"red": f"mem://red/{fecha}", "nir": f"mem://nir/{fecha}"})


class _Proveedor:
    name = "test"

    def __init__(self, escenas):
        self.escenas = escenas

    def search(self, aoi, d0, d1, nubes, limit, **kw):
        return [s for s in self.escenas if d0 <= s.datetime[:10] <= d1 and s.cloud_pct < nubes][:limit]

    def sign(self, h):
        return h


def _ndvi_por_mes(mes: int) -> float:
    return 0.5 + 0.3 * np.sin(mes / 12 * 2 * np.pi)   # una curva estacional conocida


@pytest.fixture
def bandas(monkeypatch):
    def _leer(href, bbox, **kw):
        banda, fecha = href.split("//")[1].split("/")
        v = _ndvi_por_mes(int(fecha[5:7]))
        red = 0.05
        nir = red * (1 + v) / (1 - v)   # NDVI = v exacto
        datos = np.full((20, 20), nir if banda == "nir" else red, "float32")
        if fecha.endswith("-15"):
            datos[:18] = 0.0   # una fecha casi toda nodata: 10 % válido
        return engine.BandWindow(datos, _TR, "EPSG:32618", bbox)

    monkeypatch.setattr(engine, "read_band_window", _leer)


def test_serie_mensual_y_fenologia(bandas):
    escenas = [_s2(f"2026-{m:02d}-05") for m in range(1, 12)] + [_s2("2026-06-15"), _s2("2026-03-05", tesela="T18NXL", nubes=1)]
    r = series.run_time_series(_Proveedor(escenas), AOI, Limits(), date_from="2026-01-01", date_to="2026-11-30")
    assert r["muestreo"]["fechas_analizadas"] == 13   # la otra tesela del mismo día cuenta como otra vista
    fen = r["fenologia"]
    assert fen["mensual"]["2026-03"] == pytest.approx(_ndvi_por_mes(3), abs=1e-3)
    assert fen["pico"]["fecha"] in ("2026-03-05",) and fen["minimo"]["fecha"] == "2026-09-05"
    junio = [o for o in r["observaciones"] if o["fecha"] == "2026-06-15"][0]
    assert junio["validos_pct"] == 10.0 and fen["observaciones_usadas"] == 12   # la de 10 % no entra
    assert fen["meses_sin_datos"] == []
    geo = tools_series.resultado(r)
    assert [a["kind"] for a in geo["artifacts"]] == ["table", "stats"] and len(geo["artifacts"][0]["rows"]) == 13


def test_tope_de_fechas_reparte_el_periodo():
    escenas = [_s2(str(date(2025, 1, 1).fromordinal(date(2025, 1, 1).toordinal() + 5 * i)), nubes=i % 7) for i in range(60)]
    elegidas, omitidas = series.elegir_fechas(escenas, (-74.1, 4.6, -74.09, 4.61))
    assert len(elegidas) == series.MAX_FECHAS and omitidas == 60 - series.MAX_FECHAS
    assert elegidas[0].datetime < "2025-02-01" and elegidas[-1].datetime > "2025-09-01"   # cubre el periodo


def test_escena_que_no_cubre_el_aoi_no_entra():
    lejos = _s2("2026-01-05", bbox=[-80.0, 0.0, -79.0, 1.0])
    assert series.elegir_fechas([lejos], (-74.1, 4.6, -74.09, 4.61)) == ([], 0)


def test_theil_sen_resiste_un_atipico():
    fechas = [date(2024, 1, 1), date(2024, 7, 1), date(2025, 1, 1), date(2025, 7, 1), date(2026, 1, 1)]
    valores = [0.80, 0.75, 0.70, 0.10, 0.60]   # baja 0,1 por año, con una fecha de nube mal enmascarada
    assert series.theil_sen_por_anio(fechas, valores) == pytest.approx(-0.1, abs=0.03)
    assert series.theil_sen_por_anio(fechas[:3], valores[:3]) is None


def test_errores_honestos():
    with pytest.raises(engine.ImageryError, match="índice"):
        series.run_time_series(_Proveedor([]), AOI, Limits(), index="xyz")
    with pytest.raises(engine.ImageryError, match="periodo"):
        series.run_time_series(_Proveedor([]), AOI, Limits(), date_from="2020-01-01", date_to="2026-01-01")
    with pytest.raises(engine.ImageryError, match="no hay escenas"):
        series.run_time_series(_Proveedor([]), AOI, Limits(), date_from="2026-01-01", date_to="2026-02-01")


def test_lectura_reducida_respeta_el_tope(tmp_path):
    import rasterio

    ruta = tmp_path / "b.tif"
    datos = np.ones((1200, 1200), "uint16") * 1000
    datos[:100] = 0
    with rasterio.open(ruta, "w", driver="GTiff", height=1200, width=1200, count=1, dtype="uint16",
                       crs="EPSG:32618", transform=_TR, nodata=0) as dst:
        dst.write(datos, 1)
    from rasterio.warp import transform_bounds

    bbox = transform_bounds("EPSG:32618", "EPSG:4326", 600000, 498000, 612000, 510000)
    w = engine.read_band_window(str(ruta), bbox, max_lado_px=500)
    assert max(w.data.shape) <= 500 and w.transform.a == pytest.approx(10 * 1200 / w.data.shape[1], rel=0.05)
    assert (w.data[0] == 0).all() and w.data[-1].mean() == pytest.approx(1000)   # el nodata no se mezcla
