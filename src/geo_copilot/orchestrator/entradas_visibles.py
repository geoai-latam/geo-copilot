"""HECHO para el LLM tras recortar o crecer una capa: la de ENTRADA sigue visible en el mapa.

Navegador (2026-11-29): tras `ws_overlay` intersection la capa original, sin recortar, seguía
debajo del resultado con los mismos colores y el recorte «no se notaba» hasta que el usuario pedía
apagarla. El código no la oculta (eso lo decide el LLM según lo que pidió el usuario): dice qué capa
sigue visible y la orden exacta de `map_command` para ocultarla.
"""

from __future__ import annotations

import json
from typing import Any

from geo_copilot.platform.capabilities import ToolOutcome


def _capa_visible(ref: Any, ds: str | None, working: dict) -> tuple[str, str] | None:
    """(layer_id, nombre) de la capa VISIBLE del mapa a la que apunta la referencia, o None.

    La referencia es la que pasó el LLM (`[id]`, `ds_…`, `activa`…) y `ds` el dataset al que se
    resolvió. Una capa que ESTE turno añadió (aún no está en el mapa, pero llega en la misma
    respuesta y se ve) se nombra por su `ds_…`, como la acepta `map_command`.
    """
    v = str(ref or "").strip().strip("[]")
    for capa in ((working.get("map_context") or {}).get("layers") or []):
        if not isinstance(capa, dict) or not capa.get("id"):
            continue
        if capa.get("id") == v or (capa.get("dataset_id") and capa.get("dataset_id") in (v, ds)):
            return (str(capa["id"]), str(capa.get("name") or capa["id"])) if capa.get("visible", True) else None
    previas = [p.get("layer_ref") or {} for p in (working.get("capas_previas") or []) if isinstance(p, dict)]
    del_turno = [working.get("result_layer_ref") or {}, *previas]
    for r in del_turno:
        if r.get("id") and r.get("id") in (v, ds):
            return str(r["id"]), str(r.get("name") or r["id"])
    return None


def entradas_visibles(working: dict, entradas: list[tuple[Any, str | None]]) -> list[str]:
    """Una nota por capa de entrada que sigue visible en el mapa, con la orden para ocultarla."""
    notas, vistas = [], set()
    for ref, ds in entradas:
        capa = _capa_visible(ref, ds, working)
        if capa is None or capa[0] in vistas:
            continue
        vistas.add(capa[0])
        layer_id, nombre = capa
        orden = json.dumps({"op": "set_visibility", "layer_id": layer_id, "args": {"visible": False}},
                           ensure_ascii=False)
        notas.append(
            f"«{nombre}» [{layer_id}] sigue VISIBLE en el mapa, entera y sin cambios, debajo del resultado "
            f"y con sus mismos colores (no se ocultó). Para que se vea solo el resultado: map_command {orden}"
        )
    return notas


def con_entradas_visibles(out: ToolOutcome, working: dict, entradas: list[tuple[Any, str | None]],
                          extra: str = "") -> ToolOutcome:
    """El resultado de una operación que crea una capa nueva, con el hecho de sus entradas visibles."""
    if not out.success or not (out.delta or {}).get("result_layer_ref"):
        return out
    try:
        obs = json.loads(out.observation)
    except (TypeError, ValueError):
        return out
    if not isinstance(obs, dict) or "nuevo_dataset" not in obs:
        return out  # misma capa con un campo más: no hay otra capa debajo
    if notas := entradas_visibles(working, entradas):
        obs["entradas_visibles_en_el_mapa"] = notas
    if extra:
        obs["estilo"] = extra
    out.observation = json.dumps(obs, ensure_ascii=False, default=str)
    return out
