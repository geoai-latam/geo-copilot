"""Las imágenes de una tool MCP llegan al modelo con visión (imagery_preview), por proveedor."""

from __future__ import annotations

from types import SimpleNamespace

from geo_copilot.core.llm_mensajes import (
    LLMMessage,
    format_anthropic_messages,
    format_openai_messages,
)
from geo_copilot.platform.mcp.imagenes import MAX_BASE64, imagenes_de, nota, vision_activa

PNG = {"mime": "image/png", "data": "iVBORw0KGgo="}


def _turno():
    return [LLMMessage(role="user", content="¿qué es ese parche?"),
            LLMMessage(role="assistant", tool_calls=[{"id": "c1", "function": {"name": "imagery__imagery_preview",
                                                                               "arguments": "{}"}}]),
            LLMMessage(role="tool", tool_call_id="c1", name="imagery__imagery_preview", content="{hechos}",
                       images=[PNG]),
            LLMMessage(role="assistant", content="Es un río trenzado.")]


def test_openai_la_imagen_va_en_un_turno_de_usuario_tras_la_tool():
    out = format_openai_messages(_turno())
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "user", "assistant"]
    assert out[2]["content"] == "{hechos}"
    partes = out[3]["content"]
    assert partes[1]["image_url"]["url"] == "data:image/png;base64,iVBORw0KGgo=" and partes[1]["image_url"]["detail"] == "low"


def test_openai_sin_imagenes_queda_igual_que_antes():
    turno = _turno()
    turno[2] = LLMMessage(role="tool", tool_call_id="c1", name="x", content="{hechos}")
    assert [m["role"] for m in format_openai_messages(turno)] == ["user", "assistant", "tool", "assistant"]


def test_openai_varios_tool_seguidos_no_se_parten():
    turno = _turno()
    turno.insert(3, LLMMessage(role="tool", tool_call_id="c2", name="otra", content="ok"))
    assert [m["role"] for m in format_openai_messages(turno)] == ["user", "assistant", "tool", "tool", "user",
                                                                  "assistant"]


def test_anthropic_la_imagen_va_dentro_del_tool_result():
    _, out = format_anthropic_messages(_turno())
    bloque = out[2]["content"][0]
    assert bloque["type"] == "tool_result" and bloque["content"][0] == {"type": "text", "text": "{hechos}"}
    assert bloque["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}


def test_imagenes_de_filtra_tipo_tamano_y_numero():
    c = [SimpleNamespace(type="text", text="x"),
         SimpleNamespace(type="image", mimeType="image/png", data="AAAA"),
         SimpleNamespace(type="image", mimeType="image/svg+xml", data="AAAA"),           # no es raster
         SimpleNamespace(type="image", mimeType="image/png", data="A" * (MAX_BASE64 + 1)),  # demasiado grande
         SimpleNamespace(type="image", mimeType="image/jpeg", data="BBBB"),
         SimpleNamespace(type="image", mimeType="image/png", data="CCCC")]
    assert imagenes_de(c) == [{"mime": "image/png", "data": "AAAA"}, {"mime": "image/jpeg", "data": "BBBB"}]


def test_nota_y_interruptor(monkeypatch):
    assert "se te adjunta" in nota(["image/png"], 1)
    assert "no se muestran" in nota(["image/png"], 0)
    monkeypatch.setenv("LLM_VISION", "0")
    assert not vision_activa()
    monkeypatch.delenv("LLM_VISION")
    assert vision_activa()
