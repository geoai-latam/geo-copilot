"""El PINNING de las herramientas MCP (§3.6.2): la huella de lo que decide qué hace una tool
(descripción, esquema, anotaciones y `_meta.geo`) y dónde se guarda. Si cambia, la tool se
deshabilita hasta que un administrador la re-apruebe (rug pull).

PR 9 (pinning): la huella v2 cubre también `_meta.geo` —decide qué geometría del usuario sale hacia
el servidor— y lleva el prefijo `v2:`; no entran `_meta.terranova.creditos` ni las tags (cambian sin
que cambie lo que la tool hace). Junto a la huella se guarda una COPIA de lo aprobado (`doc`) para
poder mostrar qué cambió. Los pins de antes (hash sin prefijo, sin `_meta.geo`) se re-fijan solos si
lo que cubrían no cambió: ver `aprobacion.evaluar_pin`.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Protocol

from geo_copilot.core.logging import get_logger

logger = get_logger(__name__)

#: Prefijo de la huella v2: distingue un pin nuevo de uno anterior al PR 9 (sha256 sin prefijo).
HUELLA_V2 = "v2:"


class PinStore(Protocol):
    async def get(self, clave: str) -> str | None: ...
    async def set(self, clave: str, valor: str, *, por: str = "", doc: dict | None = None) -> None: ...
    async def get_doc(self, clave: str) -> dict | None:
        """`{"doc": <lo aprobado>|None, "por": str, "en": iso}` o None si no hay copia."""
        ...


def _registro(por: str, doc: dict | None) -> dict:
    return {"doc": doc, "por": por or "desconocido", "en": datetime.now(UTC).isoformat(timespec="seconds")}


class MemoryPinStore:
    def __init__(self) -> None:
        self._d: dict[str, str] = {}
        self._docs: dict[str, dict] = {}

    async def get(self, clave: str) -> str | None:
        return self._d.get(clave)

    async def set(self, clave: str, valor: str, *, por: str = "", doc: dict | None = None) -> None:
        self._d[clave] = valor
        self._docs[clave] = _registro(por, doc)

    async def get_doc(self, clave: str) -> dict | None:
        return self._docs.get(clave)


class RedisPinStore:
    """Pins persistentes (sobreviven reinicios): un rug pull se detecta aunque la app reinicie.

    `mcp:pin:<clave>` es la huella (la clave de siempre) y `mcp:pin:<clave>:doc` quién la aprobó,
    cuándo y la copia de lo aprobado; se escriben juntas (MULTI)."""

    def __init__(self, url: str = "", *, cliente: Any = None) -> None:
        if cliente is None:
            import redis.asyncio as aioredis

            cliente = aioredis.Redis.from_url(url, decode_responses=True)
        self._r = cliente

    @staticmethod
    def _texto(valor: Any) -> str | None:
        # decode_responses=True ya da str; los tipos de redis-py 7 admiten bytes (CI)
        return valor.decode() if isinstance(valor, bytes) else valor

    async def get(self, clave: str) -> str | None:
        return self._texto(await self._r.get(f"mcp:pin:{clave}"))

    async def set(self, clave: str, valor: str, *, por: str = "", doc: dict | None = None) -> None:
        async with self._r.pipeline(transaction=True) as p:
            p.set(f"mcp:pin:{clave}", valor)
            p.set(f"mcp:pin:{clave}:doc", json.dumps(_registro(por, doc), ensure_ascii=False, default=str))
            await p.execute()

    async def get_doc(self, clave: str) -> dict | None:
        texto = self._texto(await self._r.get(f"mcp:pin:{clave}:doc"))
        return json.loads(texto) if texto else None


def doc_tool(tool: Any) -> dict:
    """Lo que decide qué hace una tool: descripción, esquema, anotaciones y `_meta.geo`."""
    anot = tool.annotations.model_dump(mode="json") if getattr(tool, "annotations", None) else None
    meta = getattr(tool, "meta", None)
    geo = meta.get("geo") if isinstance(meta, dict) else None
    return {"d": tool.description or "", "s": tool.inputSchema, "a": anot, "g": geo}


def huella_doc(doc: dict) -> str:
    texto = json.dumps(doc, sort_keys=True, ensure_ascii=False, default=str)
    return HUELLA_V2 + hashlib.sha256(texto.encode()).hexdigest()


def huella_tool(tool: Any) -> str:
    """Huella v2 de una tool (ver `doc_tool`)."""
    return huella_doc(doc_tool(tool))


def huella_v1(tool: Any) -> str:
    """La huella ANTERIOR al PR 9 (sin `_meta.geo` ni prefijo): solo para migrar los pins guardados."""
    doc = doc_tool(tool)
    texto = json.dumps({"d": doc["d"], "s": doc["s"], "a": doc["a"]}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(texto.encode()).hexdigest()
