"""Tests del benchmark agéntico (A1).

Dos capas:
1. Unitarios DETERMINISTAS (suite por defecto): el evaluador puntúa bien, las
   capas sintéticas son estables, y tasks.yaml es válido (ids únicos,
   categorías/checks conocidos) — un typo en el YAML se detecta aquí, no a
   mitad de una corrida de 20 minutos con LLM real.
2. Wrapper end-to-end (markers llm + agentic_bench): corre el runner real por
   subprocess sobre un subset host-safe. La corrida completa se hace dentro
   del contenedor app (ver tests/agentic_bench/README.md).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_BENCH = Path(__file__).parent / "agentic_bench"
sys.path.insert(0, str(_BENCH))

from evaluator import aggregate, evaluate
from synthetic import build_layer, synthetic_points, synthetic_polygons

# Vocabulario COMPLETO de checks que entiende evaluator.evaluate(). Si se añade
# un check nuevo, se registra aquí (y viceversa) — sincronía YAML ↔ evaluador.
_KNOWN_EXPECTED_KEYS = {
    "success", "partial_ok", "intent_any", "intent_optional_react",
    "trajectory_contains", "trajectory_absent", "sql_regex", "no_sql",
    "min_results", "max_results", "result_kind", "visualization_type",
    "has_symbology", "symbology_type_not", "min_services",
    "answer_regex", "answer_not_regex",
    "answer_numbers", "answer_numbers_not", "tool_regex", "has_imagery",
}
_KNOWN_CATEGORIES = {
    "simple", "aggregation", "spatial", "analytic", "multistep",
    "followup", "symbology", "external", "ambiguous", "unresolvable",
    "imagery",
}


def _load_tasks() -> list[dict]:
    return yaml.safe_load((_BENCH / "tasks.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# tasks.yaml es válido
# ---------------------------------------------------------------------------
class TestTasksYaml:
    def test_ids_unicos_y_query_presente(self):
        tasks = _load_tasks()
        ids = [t["id"] for t in tasks]
        assert len(ids) == len(set(ids)), "ids duplicados en tasks.yaml"
        assert all(t.get("query") for t in tasks)
        assert len(tasks) >= 30, "el benchmark debe tener 30+ tareas (spec A1)"

    def test_categorias_conocidas(self):
        for t in _load_tasks():
            assert t.get("category") in _KNOWN_CATEGORIES, t["id"]

    def test_checks_conocidos(self):
        for t in _load_tasks():
            unknown = set(t.get("expected") or {}) - _KNOWN_EXPECTED_KEYS
            assert not unknown, f"{t['id']}: checks desconocidos {unknown}"

    def test_setup_solo_capas_sinteticas_existentes(self):
        for t in _load_tasks():
            layer = (t.get("setup") or {}).get("previous_geojson")
            if layer:
                assert build_layer(layer)["features"], t["id"]

    def test_toda_tarea_tiene_al_menos_un_check(self):
        for t in _load_tasks():
            assert t.get("expected"), f"{t['id']} sin expected"


def _load_verdades_terranova() -> list[dict]:
    return yaml.safe_load((_BENCH / "verdades_terranova.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# verdades_terranova.yaml es válido (se corre contra la puerta con LLM real;
# aquí solo se valida el ESQUEMA, que sí entra en el CI normal).
# ---------------------------------------------------------------------------
class TestVerdadesTerranova:
    def test_ids_unicos_y_query_presente(self):
        tareas = _load_verdades_terranova()
        ids = [t["id"] for t in tareas]
        assert len(ids) == len(set(ids)), "ids duplicados en verdades_terranova.yaml"
        assert all(t.get("query") for t in tareas)

    def test_todo_check_conocido_y_presente(self):
        for t in _load_verdades_terranova():
            assert t.get("expected"), f"{t['id']} sin expected"
            unknown = set(t["expected"]) - _KNOWN_EXPECTED_KEYS
            assert not unknown, f"{t['id']}: checks desconocidos {unknown}"

    def test_tool_regex_anclado_al_nombre_entero(self):
        """Sin ancla, «secop_contratos_entidad» casaba con secop_contratos_entidad_proveedor."""
        for t in _load_verdades_terranova():
            patron = (t["expected"] or {}).get("tool_regex")
            if not patron:
                continue
            nombres = _nombres_de_tool_regex(patron)
            assert nombres, f"{t['id']}: tool_regex sin ancla `__<nombre>$`: {patron!r}"
            for n in nombres:
                assert re.search(patron, f"tn_x__{n}"), f"{t['id']}: {patron!r} no casa con {n}"
                assert not re.search(patron, f"tn_x__{n}_otra"), f"{t['id']}: casa por prefijo"
                assert not re.search(patron, f"tn_x__otra_{n}"), f"{t['id']}: casa por sufijo"

    def test_contratos_chia_caza_la_suma_con_la_personeria(self):
        """El NIT 899999172 lo comparten Alcaldía y Personería: 924 es la suma de las dos."""
        tarea = next(t for t in _load_verdades_terranova() if t["id"] == "tn-dato-contratos-chia")
        traza = [{"kind": "tool_call", "tool": "tn_contratacion__secop_contratos_entidad"}]
        bien = "La Alcaldía firmó 897 contratos por $131.443.036.408 en 2023."
        mal = "Firmó 924 contratos por $132.109.067.511 en 2023."
        assert evaluate(tarea, _ok_result(message=bien, decision_trace=traza)).ok
        assert not evaluate(tarea, _ok_result(message=mal, decision_trace=traza)).ok
        vecina = [{"kind": "tool_call", "tool": "tn_contratacion__secop_contratos_entidad_proveedor"}]
        assert not evaluate(tarea, _ok_result(message=bien, decision_trace=vecina)).ok


def test_verdades_marcan_el_perfil_de_compose_que_necesitan():
    """v-sql-* necesita el MCP sql (perfil connectors), v-hello-* el hello-geo (examples) y v-sise-* el
    dato oficial de Terrnova (terrnova: su llave y los servidores tn_* en mcp_servers.local.yaml)."""
    tareas = yaml.safe_load((_BENCH / "verdades.yaml").read_text(encoding="utf-8"))
    prefijos = {"v-sql-": "connectors", "v-hello-": "examples", "v-sise-": "terrnova"}
    for t in tareas:
        esperado = next((perfil for prefijo, perfil in prefijos.items() if t["id"].startswith(prefijo)), None)
        assert t.get("perfil") == esperado, t["id"]


_ANCLA = re.compile(r"^__(?:([a-z0-9_]+)|\(([a-z0-9_]+(?:\|[a-z0-9_]+)+)\))\$$")


def _nombres_de_tool_regex(patron: str) -> list[str]:
    """Nombres de herramienta de un `tool_regex` anclado (`__a$` o `__(a|b)$`); [] si no lo está."""
    m = _ANCLA.match(patron)
    if not m:
        return []
    return [m.group(1)] if m.group(1) else m.group(2).split("|")


def _terrnova_tools_list(url: str, llave: str) -> set[str]:
    """tools/list de una familia de Terrnova (MCP streamable HTTP). Listar no gasta créditos."""
    import httpx

    cab = {"Authorization": f"Bearer {llave}", "Accept": "application/json, text/event-stream"}

    def rpc(cliente: httpx.Client, cuerpo: dict) -> dict | None:
        r = cliente.post(url, json=cuerpo, headers=cab)
        r.raise_for_status()
        if sid := r.headers.get("mcp-session-id"):
            cab["mcp-session-id"] = sid
        texto = r.text
        if "data:" in texto[:200]:
            texto = [x[5:] for x in texto.splitlines() if x.startswith("data:")][-1]
        return json.loads(texto) if texto.strip() else None

    nombres: set[str] = set()
    with httpx.Client(timeout=60) as cliente:
        rpc(cliente, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "geo-copilot-banco", "version": "1"}}})
        rpc(cliente, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        cursor = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            res = (rpc(cliente, {"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                                 "params": params}) or {})["result"]
            nombres |= {t["name"] for t in res["tools"]}
            cursor = res.get("nextCursor")
            if not cursor:
                return nombres


@pytest.mark.integration
@pytest.mark.terranova
def test_verdades_terranova_nombran_herramientas_que_existen():
    """Caza renombres de Terrnova (p. ej. igac_predio_en_punto → predio_en_punto) contra el
    tools/list en vivo de las familias tn_* de config/mcp_servers.yaml. No gasta créditos."""
    llave = os.environ.get("TERRANOVA_LLAVE")
    if not llave:
        pytest.skip("sin TERRANOVA_LLAVE")
    config = yaml.safe_load((_BENCH.parents[1] / "config" / "mcp_servers.yaml").read_text(
        encoding="utf-8"))
    urls = [s["url"] for s in config["servers"] if str(s.get("id", "")).startswith("tn_")]
    assert urls, "config/mcp_servers.yaml no declara familias tn_*"
    existentes = set().union(*(_terrnova_tools_list(u, llave) for u in urls))
    faltan = {
        t["id"]: [n for n in _nombres_de_tool_regex(t["expected"]["tool_regex"])
                  if n not in existentes]
        for t in _load_verdades_terranova() if (t.get("expected") or {}).get("tool_regex")
    }
    faltan = {k: v for k, v in faltan.items() if v}
    assert not faltan, f"herramientas que Terrnova ya no publica: {faltan}"


# ---------------------------------------------------------------------------
# capas sintéticas deterministas
# ---------------------------------------------------------------------------
class TestSynthetic:
    def test_puntos_deterministas_con_outliers(self):
        a, b = synthetic_points(), synthetic_points()
        assert a == b  # sin aleatoriedad
        assert len(a["features"]) == 60
        valores = [f["properties"]["valor"] for f in a["features"]]
        outliers = [v for v in valores if v > 3000]
        assert len(outliers) == 3  # idx 10/30/50

    def test_poligonos_deterministas(self):
        a = synthetic_polygons()
        assert len(a["features"]) == 24
        assert a == synthetic_polygons()


# ---------------------------------------------------------------------------
# evaluador
# ---------------------------------------------------------------------------
def _ok_result(**over) -> dict:
    base = {
        "success": True, "intent": "query_data",
        "message": "Se encontraron 25 lotes.",
        "sql": "SELECT * FROM catastro.lotes LIMIT 25",
        "data": {"results": [{"a": 1}] * 25},
        "geojson": {"type": "FeatureCollection", "features": [{"f": i} for i in range(25)]},
        "agent_messages": [{"agent": "router"}, {"agent": "gis_agent"}],
        "reasoning_trace": [],
        "visualization": None, "symbology": None, "found_services": None,
    }
    base.update(over)
    return base


class TestEvaluator:
    def test_tarea_simple_pasa(self):
        task = {"id": "x", "expected": {
            "success": True, "intent_any": ["query_data"], "sql_regex": "limit",
            "trajectory_contains": ["gis_agent"], "min_results": 1, "max_results": 25,
            "result_kind": "geojson",
        }}
        v = evaluate(task, _ok_result())
        assert v.ok, v.reasons

    def test_success_falso_falla_con_razon(self):
        v = evaluate({"id": "x", "expected": {"success": True}},
                     _ok_result(success=False))
        assert not v.ok and "success" in v.reasons[0]

    def test_trayectoria_react_mapea_tools_a_agentes(self):
        # Motor ReAct: sin agent_messages, la trayectoria sale del trace.
        result = _ok_result(agent_messages=[], reasoning_trace=[
            {"kind": "tool_call", "tool": "query_database"},
            {"kind": "tool_result", "tool": "query_database"},
            {"kind": "tool_call", "tool": "analyze_layer"},
        ])
        v = evaluate({"id": "x", "expected": {
            "trajectory_contains": ["gis_agent", "python_agent"]}}, result)
        assert v.ok, v.reasons

    def test_intent_optional_react(self):
        # ReAct no emite intent — con el flag y trace presente, no penaliza.
        result = _ok_result(intent=None, reasoning_trace=[{"kind": "final"}])
        v = evaluate({"id": "x", "expected": {
            "intent_any": ["query_data"], "intent_optional_react": True}}, result)
        assert v.ok, v.reasons

    def test_result_kind_table_or_chart(self):
        result = _ok_result(
            geojson=None, visualization={"type": "table"},
            data={"results": [{"cluster": 0, "n": 30}]},
        )
        v = evaluate({"id": "x", "expected": {"result_kind": "table_or_chart"}}, result)
        assert v.ok, v.reasons
        v2 = evaluate({"id": "x", "expected": {"result_kind": "table_or_chart"}},
                      _ok_result(visualization=None, data={"results": []}, geojson=None))
        assert not v2.ok

    def test_no_sql_y_symbology_not(self):
        result = _ok_result(sql=None, symbology={"symbology_type": "cluster"})
        v = evaluate({"id": "x", "expected": {
            "no_sql": True, "symbology_type_not": "cluster"}}, result)
        assert v.checks["no_sql"] is True
        assert v.checks["symbology_type_not"] is False

    def test_partial_ok_relaja_success(self):
        result = _ok_result(success=False, partial=True)
        v = evaluate({"id": "x", "expected": {"success": True, "partial_ok": True}}, result)
        assert v.ok, v.reasons

    def test_answer_not_regex_detecta_fabricacion(self):
        v = evaluate(
            {"id": "x", "expected": {"answer_not_regex": r"hay \d+ hospitales"}},
            _ok_result(message="Hay 42 hospitales en la base de datos."),
        )
        assert not v.ok

    def test_tarea_sin_checks_falla(self):
        assert not evaluate({"id": "x", "expected": {}}, _ok_result()).ok

    def test_aggregate(self):
        from evaluator import TaskVerdict
        vs = [TaskVerdict("a", True), TaskVerdict("b", False), TaskVerdict("c", True)]
        agg = aggregate(vs)
        assert agg == {"n_tasks": 3, "n_passed": 2, "score": round(2 / 3, 4)}


# ---------------------------------------------------------------------------
# wrapper end-to-end (LLM real; subset host-safe). La corrida completa va
# dentro del contenedor (README).
# ---------------------------------------------------------------------------
@pytest.mark.llm
@pytest.mark.agentic_bench
def test_bench_subset_host(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(_BENCH / "runner.py"),
         "--category", "followup", "--out", str(tmp_path), "--timeout", "180"],
        capture_output=True, text=True, timeout=900,
    )
    assert proc.returncode == 0, proc.stderr[-2000:] or proc.stdout[-2000:]
    outputs = list(tmp_path.glob("*.json"))
    assert outputs, "el runner no escribió resultados"
    summary = json.loads(outputs[0].read_text(encoding="utf-8"))
    assert summary["n_tasks"] >= 2
    # Sanity, no exigencia: el subset conversacional debe estar mayormente sano.
    assert summary["score"] >= 0.5, summary


def test_el_runner_guarda_cada_veredicto_en_cuanto_sale(tmp_path):
    """Auditoría 2026-12-06: un banco cortado por el timeout del proceso no dejaba nada; ahora cada
    veredicto va a `<corrida>.parcial.jsonl` en cuanto sale (el resumen final lo sustituye)."""
    import runner
    from evaluator import TaskVerdict

    parcial = tmp_path / "corrida.parcial.jsonl"
    runner.anotar_parcial(parcial, TaskVerdict(task_id="a", ok=True, answer="Hay 924 lotes."))
    runner.anotar_parcial(parcial, TaskVerdict(task_id="b", ok=False, reasons=["timeout"]))
    filas = [json.loads(linea) for linea in parcial.read_text(encoding="utf-8").splitlines()]
    assert [(f["id"], f["ok"]) for f in filas] == [("a", True), ("b", False)]
    assert filas[0]["answer"] == "Hay 924 lotes."
