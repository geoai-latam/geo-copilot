"""Las IMÁGENES que devuelve una tool MCP (`ImageContent`), para que un modelo con visión las MIRE.

`imagery_preview` existe para eso: que el agente vea si un «cambio» es una mina, un río o una nube. Antes
el núcleo solo le decía al LLM «el servicio devolvió una imagen que aquí no se muestra». Ahora la imagen va
en el turno de la tool (Anthropic: dentro del `tool_result`; OpenAI y compatibles: un turno de usuario
justo después, porque su rol `tool` solo admite texto).

`LLM_VISION=0` lo apaga para un modelo sin visión: entonces se le dice al LLM que no la puede ver.
"""

from __future__ import annotations

import os
from typing import Any

MAX_IMAGENES = 2
MAX_BASE64 = 3_000_000   # ~2,2 MB de PNG: una vista previa de 1024 px cabe de sobra
_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif")


def vision_activa() -> bool:
    return os.environ.get("LLM_VISION", "1").strip().lower() not in ("0", "false", "no", "off")


def imagenes_de(contenido: list[Any] | None) -> list[dict]:
    """[{mime, data}] de los ImageContent que se pueden pasar al modelo (tope de número y de tamaño)."""
    out: list[dict] = []
    for c in contenido or []:
        if getattr(c, "type", None) != "image":
            continue
        mime, data = str(getattr(c, "mimeType", "") or ""), getattr(c, "data", None)
        if mime in _MIMES and isinstance(data, str) and 0 < len(data) <= MAX_BASE64:
            out.append({"mime": mime, "data": data})
        if len(out) == MAX_IMAGENES:
            break
    return out


def nota(tipos: list[str], adjuntas: int) -> str:
    """Lo que el LLM lee sobre el contenido no textual."""
    if adjuntas:
        resto = len(tipos) - adjuntas
        return (f"[el servicio devolvió {adjuntas} imagen(es): se te adjunta(n) a continuación; MÍRALA(S) antes "
                "de concluir]" + (f" [y {resto} contenido(s) más que aquí no se muestran]" if resto > 0 else ""))
    return (f"[el servicio devolvió además {len(tipos)} contenido(s) no textual(es) "
            f"({', '.join(sorted(set(tipos)))}) que aquí no se muestran]")
