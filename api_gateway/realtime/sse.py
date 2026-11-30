"""Формат text/event-stream и генератор SSE-стрима для подписчика ChatHub.

Наработки SSE из api_gateway_sigma: заголовки против буферизации прокси,
heartbeat-комментарии и упаковка JSON в одно событие.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncIterator, Awaitable, Callable

from fastapi import Request
from fastapi.responses import StreamingResponse

from .hub import ChatHub, SseSubscriber

logger = logging.getLogger(__name__)

# Cache-Control: no-cache — не кэшировать поток;
# X-Accel-Buffering: no — nginx не копит события до конца ответа;
# Connection: keep-alive — держать соединение открытым.
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

# Комментарий раз в N секунд, чтобы прокси и браузер не закрывали тихое соединение.
HEARTBEAT_SEC = 15.0
# Через сколько миллисекунд EventSource переподключается сам.
RETRY_MS = 3000


def pack(data: dict, event: str | None = None) -> str:
    """Одно SSE-событие. JSON в одну строку: переводы строк внутри экранированы."""
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


def comment(text: str = "") -> str:
    return f": {text}\n\n"


async def stream_subscriber(
    sub: SseSubscriber,
    is_disconnected: Callable[[], Awaitable[bool]],
    *,
    hello: dict | None = None,
    heartbeat_sec: float = HEARTBEAT_SEC,
) -> AsyncIterator[str]:
    """Отдаёт события подписчика как SSE.

    Первые байты уходят сразу (retry + hello), чтобы прокси отдал заголовки
    и EventSource перешёл в OPEN. Обычные события идут без имени (event:
    message) с тем же JSON, что и по WebSocket. None в очереди — конец стрима.
    """
    yield f"retry: {RETRY_MS}\n" + comment("open")
    if hello is not None:
        yield pack(hello, "hello")
    while True:
        try:
            message = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_sec)
        except asyncio.TimeoutError:
            if await is_disconnected():
                return
            yield comment("hb")
            continue
        if message is None:
            # Подписчик снят (переполнение): даём клиенту понять, что нужен реконнект.
            yield pack({"reason": "overflow"}, "reconnect")
            return
        yield pack(message)


def response(hub: ChatHub, key: str, request: Request, *, hello: dict | None = None,
             label: str = "chat") -> StreamingResponse:
    """SSE-ответ: подписка на ключ хаба (chat_id или room_uid) до разрыва соединения."""
    sub = hub.add_sse(key)
    logger.info(f"[realtime] SSE open {label}={key}")

    async def gen():
        try:
            async for frame in stream_subscriber(sub, request.is_disconnected, hello=hello):
                yield frame
        finally:
            sub.close()
            hub.remove_sse(key, sub)
            logger.info(f"[realtime] SSE close {label}={key}")

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)
