"""Realtime-каналы чата с агентом: WebSocket и резервный SSE.

  WS  /ws/chat/{chat_id}         — основной канал;
  GET /api/chats/{chat_id}/events — SSE для контуров, где WebSocket блокируется.

Оба канала получают одинаковые JSON-события из ChatHub.broadcast.
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request, WebSocket

from . import sse
from .hub import ChatHub

logger = logging.getLogger(__name__)


def create_router(hub: ChatHub, get_current_user: Callable[[Request], Awaitable[dict | None]]) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/chat/{chat_id}")
    async def websocket_chat(websocket: WebSocket, chat_id: str):
        hub.add_ws(chat_id, websocket)
        try:
            await websocket.accept()
            while True:
                await websocket.receive_text()
        except Exception:
            pass
        finally:
            hub.remove_ws(chat_id, websocket)

    @router.get("/api/chats/{chat_id}/events")
    async def chat_events(chat_id: str, request: Request):
        """Резервный канал событий чата (SSE), формат событий как у /ws/chat.

        event: hello     — канал подключён;
        data без event   — событие чата, тот же JSON, что по WebSocket;
        event: reconnect — сервер снял подписку, клиенту нужно переподключиться;
        : hb             — keep-alive.
        """
        user = await get_current_user(request)
        if not user:
            raise HTTPException(status_code=401, detail="Not authenticated")

        logger.info(f"[realtime] SSE user={user.get('username')} chat_id={chat_id}")
        return sse.response(hub, chat_id, request,
                            hello={"chat_id": chat_id, "transport": "sse"}, label="chat_id")

    return router
