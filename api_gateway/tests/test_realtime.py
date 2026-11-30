"""Realtime-доставка событий чата: ChatHub (WS + SSE), формат SSE, роутер."""
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from realtime import ChatHub, create_router
from realtime import sse


def run(coro):
    return asyncio.run(coro)


class FakeWS:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_json(self, message):
        if self.fail:
            raise RuntimeError("closed")
        self.sent.append(message)


def test_broadcast_reaches_ws_and_sse():
    hub = ChatHub()
    ws = FakeWS()
    hub.add_ws("c1", ws)
    sub = hub.add_sse("c1")
    other = hub.add_sse("c2")
    msg = {"is_from_bot": True, "chunk": "мысль", "kind": "live"}

    run(hub.broadcast("c1", msg))

    assert ws.sent == [msg]
    assert sub.queue.get_nowait() == msg
    assert other.queue.empty()


def test_dead_ws_removed_sse_still_delivered():
    hub = ChatHub()
    hub.add_ws("c1", FakeWS(fail=True))
    sub = hub.add_sse("c1")

    run(hub.broadcast("c1", {"type": "flow"}))

    assert hub.counts("c1") == {"ws": 0, "sse": 1}
    assert sub.queue.get_nowait() == {"type": "flow"}


def test_sse_overflow_disconnects_subscriber():
    hub = ChatHub()
    sub = hub.add_sse("c1", maxsize=2)

    async def go():
        for i in range(3):
            await hub.broadcast("c1", {"i": i})

    run(go())

    assert sub.closed
    assert hub.counts("c1")["sse"] == 0
    items = []
    while not sub.queue.empty():
        items.append(sub.queue.get_nowait())
    assert items[-1] is None  # маркер конца стрима


def test_pack_is_single_data_line():
    frame = sse.pack({"chunk": "a\nb", "kind": "live"})
    assert frame.endswith("\n\n")
    lines = frame.strip("\n").split("\n")
    assert len(lines) == 1 and lines[0].startswith("data: ")
    assert json.loads(lines[0][6:]) == {"chunk": "a\nb", "kind": "live"}
    assert sse.pack({"x": 1}, "hello").startswith("event: hello\ndata: ")


def test_stream_subscriber_frames():
    hub = ChatHub()
    sub = hub.add_sse("c1")

    async def not_disconnected():
        return False

    async def go():
        gen = sse.stream_subscriber(sub, not_disconnected, hello={"chat_id": "c1"}, heartbeat_sec=0.05)
        out = [await gen.__anext__(), await gen.__anext__()]
        out.append(await gen.__anext__())          # heartbeat без событий
        await hub.broadcast("c1", {"type": "flow", "ev": "tool_start"})
        out.append(await gen.__anext__())
        sub.close()
        out.append(await gen.__anext__())
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()
        return out

    first, hello, hb, data, end = run(go())
    assert first.startswith("retry: ")
    assert hello.startswith("event: hello\n")
    assert hb == ": hb\n\n"
    assert json.loads(data[len("data: "):]) == {"type": "flow", "ev": "tool_start"}
    assert end.startswith("event: reconnect\n")


def _client(user):
    hub = ChatHub()

    async def get_user(request):
        return user

    app = FastAPI()
    app.include_router(create_router(hub, get_user))
    return hub, TestClient(app)


def test_sse_requires_auth():
    hub, client = _client(None)
    r = client.get("/api/chats/c1/events")
    assert r.status_code == 401
    assert hub.counts("c1") == {"ws": 0, "sse": 0}


def test_ws_registered_until_disconnect():
    hub, client = _client({"username": "u"})
    with client.websocket_connect("/ws/chat/c1"):
        assert hub.counts("c1")["ws"] == 1
    assert hub.counts("c1")["ws"] == 0


def test_app_broadcast_uses_hub(monkeypatch):
    app_mod = pytest.importorskip("app")
    got = []

    async def fake(chat_id, message):
        got.append((chat_id, message))

    monkeypatch.setattr(app_mod.chat_hub, "broadcast", fake)
    run(app_mod.broadcast("c1", {"a": 1}))
    assert got == [("c1", {"a": 1})]
    # url_path_for видит и вложенные include_router (новые FastAPI не разворачивают их в app.routes).
    assert app_mod.app.url_path_for("websocket_chat", chat_id="c1") == "/ws/chat/c1"
    assert app_mod.app.url_path_for("chat_events", chat_id="c1") == "/api/chats/c1/events"
