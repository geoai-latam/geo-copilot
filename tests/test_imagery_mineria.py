"""imagery_mining_signals: cambio + cobertura final + parches con coordenadas (sin red)."""

import numpy as np
import pytest
from imagery_mcp import embeddings as emb_mod
from imagery_mcp import lienzo, mineria
from imagery_mcp.config import Limits
from rasterio.transform import from_origin

N = 40


def caja(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _emb(anio, cambiar):
    crudo = np.zeros((emb_mod.DIMS, N, N), dtype="int8")
    crudo[0] = 127                      # todos apuntan al eje 0…
    if cambiar:
        crudo[0, 5:15, 5:15] = 0        # …menos un bloque que en el año b apunta al eje 1 (cambio total)
        crudo[1, 5:15, 5:15] = 127
        crudo[0, 25:30, 25:30] = 0      # y otro bloque que cambia pero queda en bosque
        crudo[1, 25:30, 25:30] = 127
    # rejilla UTM 18N en Colombia, 10 m
    return emb_mod.Embeddings(crudo, from_origin(500000, 500400, 10, 10), "EPSG:32618", anio, ["t"])


@pytest.fixture
def falso(monkeypatch, tmp_path):
    monkeypatch.setattr(lienzo, "DIR", str(tmp_path))
    monkeypatch.setattr(emb_mod, "leer", lambda bbox, anio, lado_max=0: _emb(anio, anio == 2024))
    wc = np.full((N, N), 10, dtype="uint8")
    wc[5:15, 5:15] = mineria.SUELO_DESNUDO
    monkeypatch.setattr(mineria, "worldcover_en", lambda emb, bbox: wc)
    agua = np.zeros((N, N), dtype="uint8")
    monkeypatch.setattr(mineria, "agua_historica_en", lambda emb, bbox: agua)
    return agua


def test_indicio_solo_donde_cambio_y_quedo_desnudo(falso):
    r = mineria.run_mining_signals(caja(-75.0, 4.5, -74.9, 4.6), Limits())
    assert r["cambio_fuerte_ha"] == pytest.approx(1.25)           # 125 píxeles de 0,01 ha
    assert r["indicio_fuera_de_cauce_ha"] == pytest.approx(1.0) and r["en_cauce_historico_ha"] == 0
    assert r["cambio_fuerte_por_cobertura_2021_ha"] == {"Suelo desnudo / escasa vegetación": 1.0, "Árboles": 0.25}
    p = r["parches"]
    assert len(p) == 1 and p[0]["ha"] == pytest.approx(1.0) and p[0]["cambio_medio"] == pytest.approx(1.0, abs=1e-3)
    assert -76 < p[0]["lon"] < -74 and 4 < p[0]["lat"] < 5          # UTM 18N → Colombia
    assert "no una acusación" in r["es"] and r["parecido_al_ejemplo"] is None


def test_ejemplo_marca_lo_parecido(falso):
    # rejilla UTM: el ejemplo en coordenadas geográficas del bloque desnudo (centro ~ píxel 10,10)
    from rasterio.warp import transform as tr

    xs, ys = tr("EPSG:32618", "EPSG:4326", [500060, 500140], [500240, 500320])
    ej = caja(xs[0], ys[0], xs[1], ys[1])
    r = mineria.run_mining_signals(caja(-75.0, 4.5, -74.9, 4.6), Limits(), example_geojson=ej)
    assert r["parecido_al_ejemplo"]["ha"] > 0   # el otro bloque cambiado tiene el mismo vector en 2024


def test_parches_area_por_zapato():
    area, cx, cy = mineria._area_centro(np.array([[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]], float))
    assert (area, cx, cy) == (100.0, 5.0, 5.0)


def test_anios_al_reves(falso):
    from imagery_mcp.engine import ImageryError

    with pytest.raises(ImageryError):
        mineria.run_mining_signals(caja(-75.0, 4.5, -74.9, 4.6), Limits(), year_a=2024, year_b=2018)


def test_cambio_en_cauce_sale_aparte_no_se_esconde(falso):
    falso[5:15, 5:10] = 40          # la mitad del bloque fue agua el 40 % del tiempo (un río que se mueve)
    r = mineria.run_mining_signals(caja(-75.0, 4.5, -74.9, 4.6), Limits())
    assert r["indicio_fuera_de_cauce_ha"] == pytest.approx(0.5)
    assert r["en_cauce_historico_ha"] == pytest.approx(0.5)
    assert len(r["parches_en_cauce"]) == 1 and "minería aluvial" in r["en_cauce_significa"]


def test_nombre_de_tesela_gsw():
    assert mineria.nombre_gsw(10, -80) == "80W_10N" and mineria.nombre_gsw(0, -80) == "80W_0N"
    assert mineria.nombre_gsw(-10, 20) == "20E_10S"


def test_agua_historica_respeta_los_ceros(tmp_path, monkeypatch):
    """Regresión: con nodata=0 el VRT rellenaba los ceros y TODO salía «en cauce» (Cerrejón entero)."""
    import rasterio
    from rasterio.transform import from_origin as fo

    occ = np.zeros((400, 400), dtype="uint8")
    occ[:, 10:14] = 60                                       # un río de ~110 m dentro de la rejilla de 1 km
    ruta = tmp_path / "occurrence_80W_10Nv1_4_2021.tif"
    with rasterio.open(ruta, "w", driver="GTiff", width=400, height=400, count=1, dtype="uint8",
                       crs="EPSG:4326", transform=fo(-75.0, 4.6, 0.00025, 0.00025)) as d:
        d.write(occ, 1)
    monkeypatch.setattr(mineria, "GSW", str(tmp_path / "occurrence_{tesela}v1_4_2021.tif"))
    from rasterio.warp import transform as tr

    x, y = tr("EPSG:4326", "EPSG:32618", [-75.0], [4.6])
    emb = emb_mod.Embeddings(np.zeros((emb_mod.DIMS, 100, 100), "int8"), from_origin(x[0], y[0], 10, 10),
                             "EPSG:32618", 2024, [])
    agua = mineria.agua_historica_en(emb, (-75.0, 4.5, -74.9, 4.6))
    assert 0.02 < (agua > 0).mean() < 0.3                    # solo la franja del río, no todo


def test_el_parche_trae_su_entorno_construido(falso):
    """Las obras urbanas (bodegas de Funza, urbanización de Chía) eran los falsos positivos: el dato de
    entorno las delata sin tocar las minas de la muestra (≤4 % frente a ≥29 %)."""
    r = mineria.run_mining_signals(caja(-75.0, 4.5, -74.9, 4.6), Limits())
    assert r["parches"][0]["construido_500m_pct"] == 0.0 and "imagery_preview" in r["construido_500m_pct_significa"]


def test_construido_cerca_cuenta_en_el_circulo_y_sobre_lo_que_tiene_dato():
    emb = _emb(2024, False)                                  # 40×40 px de 10 m, origen (500000, 500400)
    wc = np.full((N, N), 10, dtype="uint8")
    wc[:, 20:] = mineria.CONSTRUIDO                          # mitad este construida
    cx, cy = 500200, 500200                                  # centro de la rejilla
    assert mineria.construido_cerca(wc, emb, cx, cy, radio_m=100) == pytest.approx(50, abs=6)
    wc[:, :20] = 0                                           # el oeste sin dato no diluye el %
    assert mineria.construido_cerca(wc, emb, cx, cy, radio_m=100) == 100.0
    assert mineria.construido_cerca(np.zeros_like(wc), emb, cx, cy) is None
