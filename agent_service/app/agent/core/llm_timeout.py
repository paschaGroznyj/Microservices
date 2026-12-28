"""Non-stream request deadlines and stream inactivity timeouts (Python 3.10+)."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import math
import logging
import os

import httpx

DEFAULT_LLM_REQUEST_TIMEOUT_SECONDS = 600.0
_STREAMS: ContextVar[list | None] = ContextVar("llm_deadline_streams", default=None)


def request_timeout_seconds() -> float:
    raw = os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", str(DEFAULT_LLM_REQUEST_TIMEOUT_SECONDS))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError("LLM_REQUEST_TIMEOUT_SECONDS must be a positive finite number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("LLM_REQUEST_TIMEOUT_SECONDS must be a positive finite number")
    return value


class LLMRequestTimeout(TimeoutError):
    """Terminal for this call: never replay a timed-out generation automatically."""


def is_llm_timeout(exc: BaseException) -> bool:
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)) or type(exc).__name__ == "APITimeoutError":
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def track_stream(stream) -> None:
    streams = _STREAMS.get()
    if streams is not None:
        streams.append(stream)


def _consume_task_error(task):
    if not task.cancelled():
        task.exception()


class AsyncLLMDeadlineMixin:
    """Bound non-stream calls and each wait for a new streaming chunk."""

    def __init__(self, **kwargs):
        seconds = kwargs.get("llm_request_timeout_seconds")
        if seconds is None:
            seconds = request_timeout_seconds()
            kwargs["llm_request_timeout_seconds"] = seconds
        kwargs.setdefault("timeout", seconds)
        kwargs.setdefault("max_retries", 0)
        super().__init__(**kwargs)

    def _timeout_error(self, *, streaming=False):
        reason = "stream inactivity" if streaming else "request"
        return LLMRequestTimeout(
            f"LLM {reason} timeout after {self.llm_request_timeout_seconds:g}s; generation aborted"
        )

    async def _agenerate(self, *args, **kwargs):
        try:
            # ainvoke on a streaming=True model also aggregates self._astream.
            # Do not put an absolute deadline around that active stream.
            if self.streaming:
                return await super()._agenerate(*args, **kwargs)
            return await asyncio.wait_for(
                super()._agenerate(*args, **kwargs), self.llm_request_timeout_seconds
            )
        except Exception as exc:
            if is_llm_timeout(exc):
                raise self._timeout_error(streaming=self.streaming) from exc
            raise

    async def _astream(self, *args, **kwargs):
        streams = []
        token = _STREAMS.set(streams)
        iterator = super()._astream(*args, **kwargs)
        try:
            while True:
                try:
                    # Fresh budget before first chunk and after every yielded
                    # chunk, including reasoning/tool-call deltas. Slow consumers
                    # do not spend the provider's inactivity budget.
                    chunk = await asyncio.wait_for(
                        iterator.__anext__(), self.llm_request_timeout_seconds
                    )
                except StopAsyncIteration:
                    break
                yield chunk
        except Exception as exc:
            if is_llm_timeout(exc):
                raise self._timeout_error(streaming=True) from exc
            raise
        finally:
            async def close_streams():
                try:
                    await iterator.aclose()
                finally:
                    # langchain-anthropic 0.3.x lacks stream.close in finally.
                    for stream in streams:
                        await stream.close()
            cleanup = asyncio.create_task(close_streams())
            try:
                done, _ = await asyncio.wait({cleanup}, timeout=1.0)
                if cleanup not in done:
                    cleanup.cancel()
                    logging.getLogger(__name__).warning("LLM stream cleanup exceeded 1s")
                elif not cleanup.cancelled():
                    # Cleanup errors must not replace the generation's timeout.
                    exc = cleanup.exception()
                    if exc is not None:
                        logging.getLogger(__name__).debug("LLM cleanup failed: %s", exc)
            finally:
                if not cleanup.done():
                    cleanup.cancel()
                    cleanup.add_done_callback(_consume_task_error)
                _STREAMS.reset(token)
