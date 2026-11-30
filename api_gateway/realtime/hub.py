"""Реестр realtime-подписчиков чата: WebSocket и SSE в одном месте.

Все события чата (эхо пользователя, статусы, чанки размышлений, flow, ws_diff,
финальный ответ, title_update) идут через ChatHub.broadcast. Он рассылает их
одинаково обоим транспортам, поэтому agent_service и chats-consumer шлют событие
в гейтвей один раз и не знают, каким каналом браузер его получит.

Гейтвей запускается одним процессом uvicorn, поэтому реестр живёт в памяти.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

# Сколько событий может накопиться у одного SSE-подписчика, пока стрим их
# не отправил. При переполнении подписчик отключается: браузер переподключится
# и досинхронизирует историю, как после обрыва WebSocket.
SSE_QUEUE_MAX = 2000


class SseSubscriber:
    """Очередь событий одного SSE-соединения."""

    __slots__ = ("queue", "closed")

    def __init__(self, maxsize: int = SSE_QUEUE_MAX):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self.closed = False

    def offer(self, message: dict) -> bool:
        """Положить событие без ожидания. False — очередь переполнена."""
        if self.closed:
            return False
        try:
            self.queue.put_nowait(message)
            return True
        except asyncio.QueueFull:
            return False

    def close(self) -> None:
        """Остановить стрим: генератор SSE получит None и завершится."""
        if self.closed:
            return
        self.closed = True
        # Освобождаем место под маркер, если очередь забита.
        while True:
            try:
                self.queue.put_nowait(None)
                return
            except asyncio.QueueFull:
                try:
                    self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass


class ChatHub:
    """chat_id → WebSocket-соединения и SSE-подписчики."""

    def __init__(self) -> None:
        self.ws: dict[str, list[Any]] = {}
        self.sse: dict[str, set[SseSubscriber]] = {}

    # ── WebSocket ──
    def add_ws(self, chat_id: str, ws: Any) -> None:
        self.ws.setdefault(str(chat_id), []).append(ws)

    def remove_ws(self, chat_id: str, ws: Any) -> None:
        key = str(chat_id)
        lst = self.ws.get(key)
        if not lst:
            return
        if ws in lst:
            lst.remove(ws)
        if not lst:
            self.ws.pop(key, None)

    # ── SSE ──
    def add_sse(self, chat_id: str, maxsize: int = SSE_QUEUE_MAX) -> SseSubscriber:
        sub = SseSubscriber(maxsize)
        self.sse.setdefault(str(chat_id), set()).add(sub)
        return sub

    def remove_sse(self, chat_id: str, sub: SseSubscriber) -> None:
        key = str(chat_id)
        subs = self.sse.get(key)
        if subs is None:
            return
        subs.discard(sub)
        if not subs:
            self.sse.pop(key, None)

    def counts(self, chat_id: str) -> dict:
        key = str(chat_id)
        return {"ws": len(self.ws.get(key, [])), "sse": len(self.sse.get(key, ()))}

    async def broadcast(self, chat_id: str, message: dict) -> None:
        """Разослать событие всем клиентам чата по WS и SSE."""
        key = str(chat_id)

        # SSE: только кладём в очередь, отправляет генератор стрима.
        for sub in list(self.sse.get(key, ())):
            if not sub.offer(message):
                logger.warning(f"[realtime] SSE-очередь переполнена, отключаю подписчика chat_id={key}")
                sub.close()
                self.remove_sse(key, sub)

        dead = []
        for ws in list(self.ws.get(key, [])):
            try:
                await ws.send_json(message)
            except Exception as e:
                logger.debug(f"WS send failed for chat_id={key}: {e}")
                dead.append(ws)
        for ws in dead:
            self.remove_ws(key, ws)


# Один реестр на процесс гейтвея.
chat_hub = ChatHub()
