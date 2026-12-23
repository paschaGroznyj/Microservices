"""Anthropic adapter with the same inactivity/non-stream timeout policy as the OpenAI adapter."""
from __future__ import annotations

from langchain_anthropic import ChatAnthropic
from pydantic import Field

from .llm_timeout import AsyncLLMDeadlineMixin, request_timeout_seconds, track_stream


class ChatAnthropicWithTimeout(AsyncLLMDeadlineMixin, ChatAnthropic):
    llm_request_timeout_seconds: float = Field(
        default_factory=request_timeout_seconds, gt=0, allow_inf_nan=False
    )

    async def _acreate(self, payload):
        result = await super()._acreate(payload)
        if payload.get("stream"):
            track_stream(result)
        return result
