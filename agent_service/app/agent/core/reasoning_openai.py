"""ChatOpenAI, который не теряет текст рассуждений из стрима.

Cloud.ru (OpenAI-совместимый endpoint) отдаёт reasoning отдельным полем
``delta.reasoning_content`` (у части провайдеров ``delta.reasoning``).
langchain-openai 0.3.x переносит из delta только content/role/tool_calls/
function_call, поэтому поле пропадало. Здесь оно кладётся в
``additional_kwargs["reasoning_content"]``: при сложении чанков строки
склеиваются, и event_loop читает его оттуда же. Без стрима (фолбэк на
ainvoke) поле берётся из ``message.reasoning`` / ``message.reasoning_content``.

prompt_tokens_exclude_cached: у части моделей (GigaChat 4) prompt_tokens
приходит БЕЗ закешированной части, а остальной код считает, что input_tokens
её включает. Флаг досчитывает cached_tokens в prompt_tokens/total_tokens.
"""
from __future__ import annotations

from typing import Any, Optional

from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import Field

from .llm_timeout import AsyncLLMDeadlineMixin, request_timeout_seconds

REASONING_KEYS = ("reasoning_content", "reasoning")
# Cloud.ru/OpenAI-compatible gateways have used several wire shapes for GPT
# reasoning.  Keep these separate from ordinary answer content: only blocks with
# an explicit reasoning/thinking type are accepted from the content area.
_STRUCTURED_REASONING_KEYS = ("reasoning_summary", "reasoning_details", "thinking")
_REASONING_BLOCK_TYPES = {
    "reasoning", "thinking", "redacted_thinking", "reasoning_summary",
    "reasoning_detail", "reasoning.text", "reasoning_text", "reasoning_content",
    "thinking_text", "summary", "summary_text",
}


def _structured_text(value: Any) -> str:
    """Flatten text-bearing values used by reasoning/summary blocks."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_structured_text(item) for item in value)
    if isinstance(value, dict):
        # Do not stringify arbitrary dictionaries: signatures/metadata must not
        # leak into the visible reasoning stream.
        for key in ("text", "thinking", "reasoning", "reasoning_content", "summary_text"):
            if key in value:
                text = _structured_text(value[key])
                if text:
                    return text
        for key in ("summary", "details", "content", "parts"):
            if key in value:
                text = _structured_text(value[key])
                if text:
                    return text
    return ""


def _reasoning_from_value(value: Any) -> str:
    """Extract reasoning from a known reasoning field or typed content block."""
    if isinstance(value, dict):
        block_type = str(value.get("type") or "").strip().lower()
        if block_type and block_type not in _REASONING_BLOCK_TYPES:
            return ""
        return _structured_text(value)
    return _structured_text(value)


def _reasoning_from_delta(delta: dict) -> str:
    for key in REASONING_KEYS + _STRUCTURED_REASONING_KEYS:
        if key in delta:
            text = _reasoning_from_value(delta[key])
            if text:
                return text
    # Some gateways put typed reasoning blocks under the otherwise normal
    # content key.  Ordinary {type: text} answer blocks are deliberately ignored.
    content = delta.get("content")
    if isinstance(content, list):
        text = "".join(
            _reasoning_from_value(block)
            for block in content
            if isinstance(block, dict)
            and str(block.get("type") or "").strip().lower() in _REASONING_BLOCK_TYPES
        )
        if text:
            return text
    return ""


def delta_reasoning(chunk: dict) -> str:
    """Текст рассуждения из одного SSE-чанка, включая structured blocks."""
    choices = chunk.get("choices") or (chunk.get("chunk") or {}).get("choices") or []
    if not choices:
        return ""
    delta = choices[0].get("delta") or {}
    return _reasoning_from_delta(delta)


def include_cached_in_prompt(usage: Any) -> Any:
    """Копия usage, где prompt_tokens и total_tokens включают cached_tokens."""
    if not isinstance(usage, dict):
        return usage
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    if not isinstance(cached, int) or cached <= 0:
        return usage
    fixed = dict(usage)
    fixed["prompt_tokens"] = int(usage.get("prompt_tokens") or 0) + cached
    if "total_tokens" in usage:
        fixed["total_tokens"] = int(usage.get("total_tokens") or 0) + cached
    return fixed


class ChatOpenAIWithReasoning(AsyncLLMDeadlineMixin, ChatOpenAI):
    llm_request_timeout_seconds: float = Field(
        default_factory=request_timeout_seconds, gt=0, allow_inf_nan=False
    )
    prompt_tokens_exclude_cached: bool = False

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict,
        default_chunk_class: type,
        base_generation_info: Optional[dict],
    ) -> Optional[ChatGenerationChunk]:
        if self.prompt_tokens_exclude_cached and isinstance(chunk.get("usage"), dict):
            chunk = {**chunk, "usage": include_cached_in_prompt(chunk["usage"])}
        gen = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if gen is None or not isinstance(gen.message, AIMessageChunk):
            return gen
        text = delta_reasoning(chunk)
        if text:
            # один ключ на все варианты: иначе при reasoning + reasoning_content текст задвоится
            gen.message.additional_kwargs["reasoning_content"] = text
        return gen

    def _create_chat_result(self, response: Any, generation_info: Optional[dict] = None) -> ChatResult:
        data = response if isinstance(response, dict) else response.model_dump()
        if self.prompt_tokens_exclude_cached and isinstance(data.get("usage"), dict):
            data = {**data, "usage": include_cached_in_prompt(data["usage"])}
        result = super()._create_chat_result(data, generation_info)
        for gen, choice in zip(result.generations, data.get("choices") or []):
            msg = (choice or {}).get("message") or {}
            text = ""
            for key in REASONING_KEYS + _STRUCTURED_REASONING_KEYS:
                if key in msg:
                    text = _reasoning_from_value(msg[key])
                    if text:
                        break
            if not text and isinstance(msg.get("content"), list):
                text = "".join(
                    _reasoning_from_value(block)
                    for block in msg["content"]
                    if isinstance(block, dict)
                    and str(block.get("type") or "").strip().lower() in _REASONING_BLOCK_TYPES
                )
            if text and isinstance(gen.message, AIMessage):
                gen.message.additional_kwargs["reasoning_content"] = text
        return result
