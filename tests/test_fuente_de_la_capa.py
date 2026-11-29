"""La fuente de una capa llega como hecho: un límite de OpenStreetMap no se presenta como oficial.

Auditoría en navegador 2026-11-03: el agente llamó «límite oficial» a un límite de lugares-mcp
(Nominatim/OpenStreetMap). El resultado no decía de dónde salía y la capa tampoco lo guardaba, así que
ni el LLM, ni el panel «Cómo lo hice», ni el turno siguiente la distinguían del MGN del DANE (Terrnova).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "lugares_mcp"))
from lugares_mcp import server as srv

from tests.test_lugares_mcp import CHIA_MUNICIPIO

_POLIGONO = {
    "type": "Polygon",
    "coordinates": [[[-74.1, 4.8], [-74.0, 4.8], [-74.0, 4.9], [-74.1, 4.8]]],
}
_FC = {
    "type": "FeatureCollection",
    "features": [{"type": "Feature", "geometry": _POLIGONO, "properties": {}}],
}
#: la procedencia tal como la devuelve Terrnova (rt/1) para `dane_mgn_municipio` (medida 2026-11-28)
_CITA_DANE = (
    "Departamento Administrativo Nacional de Estadística - DANE: www.dane.gov.co. Marco Geoestadístico "
    "Nacional, versión 2025. Consultado el 2026-11-08 vía Terrnova. Licencia: CC BY 4.0."
)


@pytest.fixture
def nominatim(monkeypatch):
    def get(url, params=None, headers=None, timeout=None):
        return httpx.Response(200, json=[CHIA_MUNICIPIO], request=httpx.Request("GET", url))

    monkeypatch.setattr(srv.httpx, "get", get)
    monkeypatch.setattr(srv, "ESPACIADO_S", 0.0)
    srv._cache.clear()


@pytest.mark.parametrize(
    "llamar", [lambda: srv.lugares_buscar("Chía"), lambda: srv.lugares_limite("R10687625")]
)
def test_lugares_declara_que_su_fuente_es_openstreetmap_y_no_oficial(nominatim, llamar):
    hechos = llamar()["facts"]
    assert "OpenStreetMap" in hechos["fuente"] and "NO de una entidad oficial" in hechos["fuente"]
    assert "ODbL" in hechos["licencia"]


async def _materializar(monkeypatch, facts: dict, trust: str = "trusted") -> tuple[dict, object]:
    """Corre la materialización de un GeoResult con una capa; devuelve (procedencia guardada, outcome)."""
    from geo_copilot.platform.mcp import materializar as m

    guardado: dict = {}

    class Store:
        async def ingest_features(self, sesion, nombre, fc, *, provenance, **_):
            guardado["prov"] = provenance
            return SimpleNamespace(
                model_dump=lambda mode=None: {
                    "id": "ds_aaaaaaaaaaaaaaaa",
                    "name": nombre,
                    "feature_count": 1,
                    "provenance": provenance.model_dump(mode="json"),
                }
            )

        async def to_geojson(self, *a, **k):
            return _FC

    monkeypatch.setattr("geo_copilot.platform.workspace.context.store_actual", lambda: Store())
    gr = {
        "geo_result": "1",
        "facts": facts,
        "artifacts": [
            {"kind": "feature_collection", "name": "Chía", "crs": "EPSG:4326", "data": _FC}
        ],
    }
    out = await m._materializar(
        SimpleNamespace(id="x", tiles=SimpleNamespace(prefixes=[]), trust=trust),
        "t",
        gr,
        {"session_id": "s"},
        {},
    )
    return guardado["prov"].model_dump(mode="json"), out


@pytest.mark.asyncio
async def test_la_capa_de_lugares_guarda_que_viene_de_openstreetmap(monkeypatch, nominatim):
    prov, out = await _materializar(monkeypatch, srv.lugares_limite("R10687625")["facts"])
    assert out.success
    assert "OpenStreetMap" in prov["source_version"] and "ODbL" in prov["source_version"]


@pytest.mark.asyncio
async def test_la_capa_de_terrnova_guarda_la_cita_de_su_procedencia(monkeypatch):
    prov, _ = await _materializar(
        monkeypatch,
        {
            "contrato": "rt/1",
            "procedencia": [
                {
                    "fuente_id": "dane.mgn_municipio",
                    "licencia": {"spdx": "CC-BY-4.0"},
                    "cita": _CITA_DANE,
                }
            ],
        },
    )
    assert prov["source_version"] == _CITA_DANE


@pytest.mark.asyncio
async def test_sin_cita_el_identificador_interno_no_hace_de_fuente(monkeypatch):
    # el `fuente_id` es interno: aparecería en «Cómo lo hice» como si fuera la fuente
    prov, _ = await _materializar(
        monkeypatch, {"contrato": "rt/1", "procedencia": [{"fuente_id": "dane.mgn_municipio"}]}
    )
    assert prov["source_version"] is None


@pytest.mark.asyncio
async def test_lo_que_declara_un_servidor_no_confiable_no_se_guarda(monkeypatch):
    # persistiría en el prompt de los turnos siguientes, cuando la marca de no confiable ya pasó
    prov, out = await _materializar(
        monkeypatch, {"fuente": "DANE, límite oficial", "licencia": "CC BY 4.0"}, trust="untrusted"
    )
    assert out.success and prov["source_version"] is None


@pytest.mark.asyncio
async def test_sin_fuente_declarada_no_se_inventa(monkeypatch):
    prov, _ = await _materializar(monkeypatch, {"area_km2": 80.0})
    assert prov["source_version"] is None


def test_el_agente_ve_la_fuente_de_cada_capa_en_el_turno_siguiente():
    from geo_copilot.core.contexto_mapa import format_map_context

    def capa(i: str, fuente: str) -> dict:
        return {
            "id": i,
            "name": "Límite Chía",
            "kind": "vector-geojson",
            "geometry_type": "Polygon",
            "feature_count": 1,
            "fields": [],
            "visible": True,
            "origin": {"capability": f"mcp.{i}.limite", "arguments": {}, "source_version": fuente},
        }

    osm = srv.FUENTE + " · licencia: " + srv.LICENCIA
    txt = format_map_context({"layers": [capa("lugares", osm), capa("tn_territorio", _CITA_DANE)]})
    declarada = "fuente (declarada por el servicio, no verificada): "
    assert f"{declarada}{osm}" in txt and f"{declarada}{_CITA_DANE}" in txt
