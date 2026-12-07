"""lugares-mcp `lugares_direccion`: una DIRECCIÓN a su punto, con el puntaje y el tipo de coincidencia.

2026-11-29 (demo Terrnova): con Nominatim, «Calle 35 # 6-29, Bogotá» caía en el eje de la Calle 35 en
otro barrio y las `*_en_punto` respondían por otro predio. Las respuestas de Esri están grabadas tal
como llegaron del World GeocodeServer (medidas el 2026-11-29): la placa (`PointAddress`, 95,53), una
vía sin número que cae en Brazuelos (`StreetName`) y un texto sin sentido que «coincide» con un código
postal de México. Sin red; la prueba en vivo va marcada `integration`.
"""
from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "lugares_mcp"))
from lugares_mcp import direcciones
from lugares_mcp import server as srv

CALLE_35 = {"spatialReference": {"wkid": 4326, "latestWkid": 4326}, "candidates": [{
    "address": "Calle 35 6 29, Bogotá, Bogotá, D.C., Distrito Capital",
    "location": {"x": -74.066097910547, "y": 4.622101180545}, "score": 95.53,
    "attributes": {"Score": 95.53, "Match_addr": "Calle 35 6 29, Bogotá, Bogotá, D.C., Distrito Capital",
                   "Addr_type": "PointAddress"},
    "extent": {"xmin": -74.067097910547, "ymin": 4.621101180545, "xmax": -74.065097910547,
               "ymax": 4.623101180545}}]}
CARRERA_7 = {"spatialReference": {"wkid": 4326, "latestWkid": 4326}, "candidates": [{
    "address": "Carrera 7, Brazuelos Occidental, Bogotá, Distrito Capital",
    "location": {"x": -74.123505257329, "y": 4.49677799347}, "score": 94.09,
    "attributes": {"Match_addr": "Carrera 7, Brazuelos Occidental, Bogotá, Distrito Capital",
                   "Addr_type": "StreetName"},
    "extent": {"xmin": -74.124505257329, "ymin": 4.49577799347, "xmax": -74.122505257329,
               "ymax": 4.49777799347}}]}
SIN_SENTIDO = {"spatialReference": {"wkid": 4326, "latestWkid": 4326}, "candidates": [{
    "address": "99999, Moyahua de Estrada, Zacatecas", "location": {"x": -103.2857939, "y": 21.1822401},
    "score": 76.67, "attributes": {"Match_addr": "99999, Moyahua de Estrada, Zacatecas", "Addr_type": "Postal"},
    "extent": {"xmin": -103.3317939, "ymin": 21.1362401, "xmax": -103.2397939, "ymax": 21.2282401}}]}
#: Nominatim con la misma dirección: el eje de la vía (lo medido que motivó la herramienta)
NOMINATIM_VIA = [{"osm_type": "way", "osm_id": 1, "addresstype": "road", "lat": "4.6301", "lon": "-74.0702",
                  "display_name": "Calle 35, Teusaquillo, Bogotá, Colombia"}]


@pytest.fixture
def geocodificador(monkeypatch):
    pedidos: list[tuple[str, dict]] = []
    respuesta: dict = {"json": CALLE_35, "status": 200}

    def get(url, params=None, headers=None, timeout=None):
        pedidos.append((url, dict(params or {})))
        return httpx.Response(respuesta["status"], json=respuesta["json"], request=httpx.Request("GET", url))

    monkeypatch.setattr(srv.httpx, "get", get)
    monkeypatch.setattr(srv, "ESPACIADO_S", 0.0)
    for var in ("LUGARES_DIRECCIONES_PROVEEDOR", "LUGARES_ARCGIS_API_KEY", "ARCGIS_API_KEY",
                "LUGARES_ESRI_FOR_STORAGE"):
        monkeypatch.delenv(var, raising=False)
    srv._cache.clear()
    return pedidos, respuesta


def test_la_placa_sale_como_punto_con_sus_hechos_y_su_fuente(geocodificador):
    pedidos, _ = geocodificador
    sc = srv.lugares_direccion("Calle 35 # 6-29, Bogotá", codigo_pais="co")
    (c,) = sc["facts"]["candidatos"]
    assert c["lon"] == pytest.approx(-74.0660979) and c["lat"] == pytest.approx(4.6221012)
    assert c["puntaje"] == 95.53 and c["tipo_coincidencia"] == "PointAddress"
    assert "placa" in c["significado"]
    assert c["direccion"] == "Calle 35 6 29, Bogotá, Bogotá, D.C., Distrito Capital"
    hechos = sc["facts"]
    assert hechos["proveedor"] == "esri" and "Esri" in hechos["fuente"] and "NO de una entidad oficial" in hechos["fuente"]
    assert "forStorage=false" in hechos["terminos"] and "no se deben guardar" in hechos["terminos"]
    # el punto queda como capa (para verlo y usarlo) y sus coordenadas como hecho (para las *_en_punto)
    (art,) = sc["artifacts"]
    assert art["kind"] == "feature_collection" and art["crs"] == "EPSG:4326"
    (f,) = art["data"]["features"]
    assert f["geometry"] == {"type": "Point", "coordinates": [c["lon"], c["lat"]]}
    assert f["properties"]["tipo_coincidencia"] == "PointAddress"
    url, params = pedidos[0]
    assert url == f"{direcciones.ESRI_URL}/findAddressCandidates"
    assert params["SingleLine"] == "Calle 35 # 6-29, Bogotá" and params["countryCode"] == "CO"
    assert params["forStorage"] == "false" and "token" not in params


def test_sin_pais_no_se_pone_ninguno(geocodificador):
    pedidos, _ = geocodificador
    srv.lugares_direccion("Calle 35 # 6-29, Bogotá")
    assert "countryCode" not in pedidos[0][1]


def test_una_via_sin_numero_dice_que_no_es_la_direccion(geocodificador):
    _, respuesta = geocodificador
    respuesta["json"] = CARRERA_7
    (c,) = srv.lugares_direccion("Carrera 7, Bogotá")["facts"]["candidatos"]
    assert c["tipo_coincidencia"] == "StreetName" and "NO la dirección pedida" in c["significado"]


def test_un_texto_sin_sentido_trae_su_coincidencia_tal_cual(geocodificador):
    """No se filtra por puntaje ni por país: el hecho (Postal, 76,67, Zacatecas) llega a quien juzga."""
    _, respuesta = geocodificador
    respuesta["json"] = SIN_SENTIDO
    (c,) = srv.lugares_direccion("zzzzqqq 99999")["facts"]["candidatos"]
    assert c["tipo_coincidencia"] == "Postal" and c["puntaje"] == 76.67 and "código postal" in c["significado"]


def test_ninguna_coincidencia_y_error_del_servicio(geocodificador):
    _, respuesta = geocodificador
    respuesta["json"] = {"candidates": []}
    sc = srv.lugares_direccion("Calle 1 # 1-1, Ninguna")
    assert sc["facts"]["nota"] == "ninguna dirección encontrada" and sc["artifacts"] == []
    respuesta["json"] = {"error": {"code": 498, "message": "Invalid Token", "details": []}}
    assert "498" in srv.lugares_direccion("Calle 2 # 2-2, Bogotá")["error"]
    respuesta["status"] = 503
    assert "HTTP 503" in srv.lugares_direccion("Calle 3 # 3-3, Bogotá")["error"]


def test_un_error_dentro_de_un_200_no_queda_en_cache(geocodificador):
    """Esri responde HTTP 200 con {"error": ...} (p. ej. 498 token vencido): reintentar debe volver a pedir."""
    pedidos, respuesta = geocodificador
    respuesta["json"] = {"error": {"code": 498, "message": "Invalid Token", "details": []}}
    assert "498" in srv.lugares_direccion("Calle 35 # 6-29, Bogotá")["error"]
    respuesta["json"] = CALLE_35
    (c,) = srv.lugares_direccion("Calle 35 # 6-29, Bogotá")["facts"]["candidatos"]
    assert c["tipo_coincidencia"] == "PointAddress" and len(pedidos) == 2


def test_entradas_invalidas(geocodificador, monkeypatch):
    assert "error" in srv.lugares_direccion("   ")
    assert "error" in srv.lugares_direccion("x" * 201)
    assert "error" in srv.lugares_direccion("Calle 35 # 6-29", codigo_pais="Colombia")
    assert "error" not in srv.lugares_direccion("Calle 35 # 6-29", codigo_pais="COL")
    monkeypatch.setenv("LUGARES_DIRECCIONES_PROVEEDOR", "google")
    assert "no es uno de" in srv.lugares_direccion("Calle 35 # 6-29")["error"]  # no se adivina otro


def test_con_clave_va_el_token_fuera_de_la_cache_y_para_guardar(geocodificador, monkeypatch):
    pedidos, _ = geocodificador
    monkeypatch.setenv("LUGARES_ARCGIS_API_KEY", "clave-1")
    monkeypatch.setenv("LUGARES_ESRI_FOR_STORAGE", "true")
    sc = srv.lugares_direccion("Calle 35 # 6-29, Bogotá")
    assert pedidos[0][1]["token"] == "clave-1" and pedidos[0][1]["forStorage"] == "true"
    assert "se pueden guardar" in sc["facts"]["terminos"]
    monkeypatch.setenv("LUGARES_ARCGIS_API_KEY", "clave-2")
    srv.lugares_direccion("Calle 35 # 6-29, Bogotá")
    assert len(pedidos) == 1  # la misma dirección sale de la caché; el token no es parte de la clave
    assert all("clave" not in str(k) for k in srv._cache)


def test_forstorage_sin_clave_no_se_pide(geocodificador, monkeypatch):
    pedidos, _ = geocodificador
    monkeypatch.setenv("LUGARES_ESRI_FOR_STORAGE", "true")
    srv.lugares_direccion("Calle 35 # 6-29, Bogotá")
    assert pedidos[0][1]["forStorage"] == "false"


def test_con_nominatim_el_eje_de_la_via_se_dice(geocodificador, monkeypatch):
    pedidos, respuesta = geocodificador
    monkeypatch.setenv("LUGARES_DIRECCIONES_PROVEEDOR", "nominatim")
    respuesta["json"] = NOMINATIM_VIA
    sc = srv.lugares_direccion("Calle 35 # 6-29, Bogotá", codigo_pais="CO")
    (c,) = sc["facts"]["candidatos"]
    assert c["tipo_coincidencia"] == "road" and "NO la placa" in c["significado"] and c["puntaje"] is None
    assert sc["facts"]["proveedor"] == "nominatim" and "ODbL" in sc["facts"]["licencia"]
    assert pedidos[0][0] == f"{srv.NOMINATIM}/search" and pedidos[0][1]["countrycodes"] == "co"
    assert "error" in srv.lugares_direccion("Calle 35", codigo_pais="COL")  # Nominatim: solo 2 letras


def test_la_herramienta_tiene_scope():
    assert srv.SCOPES["lugares_direccion"] == "lugares:read"


@pytest.mark.integration
def test_en_vivo_la_placa_de_esri(monkeypatch):
    """Una sola petición real al World GeocodeServer (pytest -m integration)."""
    monkeypatch.delenv("LUGARES_DIRECCIONES_PROVEEDOR", raising=False)
    srv._cache.clear()
    c = srv.lugares_direccion("Calle 35 # 6-29, Bogotá", codigo_pais="CO")["facts"]["candidatos"][0]
    assert c["tipo_coincidencia"] == "PointAddress" and c["puntaje"] >= 90
    assert abs(c["lon"] + 74.0661) < 0.001 and abs(c["lat"] - 4.6221) < 0.001


#: «Plaza de Bolívar, Manizales» en el World GeocodeServer (medido el 2026-12-05): dos candidatos con
#: puntaje 100, la plaza (parque) y un «Tourist Attraction» a 2,5 km.
PLAZA_MANIZALES = {"spatialReference": {"wkid": 4326, "latestWkid": 4326}, "candidates": [
    {"address": "Plaza De Bolivar", "location": {"x": -75.49533, "y": 5.06403}, "score": 100,
     "attributes": {"Match_addr": "Plaza De Bolivar", "Addr_type": "POI", "Type": "Tourist Attraction"}},
    {"address": "Plaza De Bolívar", "location": {"x": -75.51744, "y": 5.06813}, "score": 100,
     "attributes": {"Match_addr": "Plaza De Bolívar", "Addr_type": "POI", "Type": "Other Parks and Outdoors"}},
]}


def test_dos_lugares_empatados_y_lejos_se_dicen_con_su_categoria(geocodificador):
    pedidos, respuesta = geocodificador
    respuesta["json"] = PLAZA_MANIZALES
    sc = srv.lugares_direccion("Plaza de Bolívar, Manizales", codigo_pais="co")
    hechos = sc["facts"]
    assert next(iter(hechos)) == "aviso"  # primero: el resultado llega recortado a quien lo juzga
    assert "2 candidatos empatan" in hechos["aviso"] and "2.5 km" in hechos["aviso"]
    assert [c["categoria"] for c in hechos["candidatos"]] == ["Tourist Attraction", "Other Parks and Outdoors"]
    assert "Type" in pedidos[0][1]["outFields"]


def test_sin_empate_no_hay_aviso(geocodificador):
    _, respuesta = geocodificador
    respuesta["json"] = CALLE_35
    assert "aviso" not in srv.lugares_direccion("Calle 35 # 6-29, Bogotá", codigo_pais="co")["facts"]


def test_empatados_en_el_mismo_sitio_no_son_ambiguos():
    a = {"lon": -74.0, "lat": 4.6, "puntaje": 100}
    assert direcciones.aviso_de_empate([a, {**a, "lon": -74.001}]) is None  # ~110 m: el mismo lugar
    assert direcciones.aviso_de_empate([a, {**a, "puntaje": 90, "lon": -75.0}]) is None  # no empatan
