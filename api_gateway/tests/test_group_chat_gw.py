"""Тесты group_chat_gw.py — роутер общего чата.
router монтируем в чистое FastAPI; _http / _get_current_user / admin — моки.
chats_service по сети не дёргаем.
"""
import os

import asyncio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import group_chat_gw as gw


ADMIN = "admin_user"
USER = {"user_id": 56, "username": "pavel"}


@pytest.fixture()
def http_mock(mocker):
    return mocker.AsyncMock()


@pytest.fixture()
def bind_gw(mocker, http_mock):
    """Привязываем router к мокам и возвращаем (client, http_mock, set_user)."""
    user_holder = {"user": USER}

    async def _get_user(request):
        return user_holder["user"]

    gw.bind(http_mock, "http://chats", _get_user, {ADMIN})
    app = FastAPI()
    app.include_router(gw.router)
    client = TestClient(app)

    def set_user(u):
        user_holder["user"] = u

    return client, http_mock, set_user


def _resp(mocker, data, status=200, text=""):
    r = mocker.MagicMock()
    r.json.return_value = data
    r.status_code = status
    r.text = text
    return r


# ---------- send ----------

def test_group_send_proxies_to_chats(bind_gw, mocker):
    client, http_mock, _ = bind_gw
    http_mock.post.return_value = _resp(mocker, {"ok": True, "id": 1})
    r = client.post("/api/group/room1/send", json={"message": "hi"})
    assert r.status_code == 200 and r.json()["ok"] is True
    # в chats ушёл правильный payload
    _, kwargs = http_mock.post.call_args
    assert kwargs["json"]["room_uid"] == "room1"
    assert kwargs["json"]["gateway_target"] == "main"


def test_group_send_unauthenticated_401(bind_gw):
    client, _, set_user = bind_gw
    set_user(None)
    r = client.post("/api/group/room1/send", json={"message": "hi"})
    assert r.status_code == 401


# ---------- messages / pinned ----------

def test_group_messages_forwards_pagination(bind_gw, mocker):
    client, http_mock, _ = bind_gw
    http_mock.get.return_value = _resp(mocker, {"items": []})
    r = client.get("/api/group/room1/messages?limit=10&offset=5")
    assert r.status_code == 200
    _, kwargs = http_mock.get.call_args
    # viewer_id: chats_service отдаёт галочки и свою отметку прочтения
    assert kwargs["params"] == {"limit": 10, "offset": 5, "viewer_id": 56}


# ---------- delete: флаг is_admin ----------

def test_group_delete_passes_is_admin_true_for_admin(bind_gw, mocker):
    client, http_mock, set_user = bind_gw
    set_user({"user_id": 1, "username": ADMIN})
    http_mock.post.return_value = _resp(mocker, {"ok": True})
    client.post("/api/group/message/delete", json={"message_id": 9})
    _, kwargs = http_mock.post.call_args
    assert kwargs["json"]["is_admin"] is True


def test_group_delete_is_admin_false_for_regular(bind_gw, mocker):
    client, http_mock, _ = bind_gw
    http_mock.post.return_value = _resp(mocker, {"ok": True})
    client.post("/api/group/message/delete", json={"message_id": 9})
    _, kwargs = http_mock.post.call_args
    assert kwargs["json"]["is_admin"] is False


# ---------- pin: только админ ----------

def test_group_pin_forbidden_for_regular_user(bind_gw):
    client, _, _ = bind_gw
    r = client.post("/api/group/message/pin", json={"message_id": 9, "is_pinned": True})
    assert r.status_code == 403


def test_group_pin_allowed_for_admin(bind_gw, mocker):
    client, http_mock, set_user = bind_gw
    set_user({"user_id": 1, "username": ADMIN})
    http_mock.post.return_value = _resp(mocker, {"ok": True})
    r = client.post("/api/group/message/pin", json={"message_id": 9, "is_pinned": True})
    assert r.status_code == 200


# ---------- _broadcast ----------

def test_broadcast_drops_dead_sockets(mocker):
    class WS:
        def __init__(self, fail):
            self.fail = fail
            self.sent = []
        async def send_json(self, ev):
            if self.fail:
                raise RuntimeError("closed")
            self.sent.append(ev)
    alive, dead = WS(False), WS(True)
    gw.group_connections["roomX"] = [alive, dead]
    asyncio.run(gw._broadcast("roomX", {"type": "msg"}))
    assert alive.sent == [{"type": "msg"}]
    assert dead not in gw.group_connections["roomX"]  # мёртвый удалён


# ---------- резервный SSE-канал комнаты ----------

def test_group_events_sse_requires_auth(bind_gw):
    client, _, set_user = bind_gw
    set_user(None)
    r = client.get("/api/group/room1/events")
    assert r.status_code == 401
    assert gw.group_hub.counts("room1") == {"ws": 0, "sse": 0}


def test_group_broadcast_reaches_ws_and_sse():
    class WS:
        def __init__(self):
            self.sent = []
        async def send_json(self, ev):
            self.sent.append(ev)
    ws = WS()
    gw.group_hub.add_ws("roomS", ws)
    sub = gw.group_hub.add_sse("roomS")
    other = gw.group_hub.add_sse("roomT")
    try:
        ev = {"event": "new_message", "room_uid": "roomS", "message": {"id": 1}}
        asyncio.run(gw._broadcast("roomS", ev))
        assert ws.sent == [ev]
        assert sub.queue.get_nowait() == ev
        assert other.queue.empty()
    finally:
        gw.group_hub.remove_ws("roomS", ws)
        gw.group_hub.remove_sse("roomS", sub)
        gw.group_hub.remove_sse("roomT", other)


def test_group_ws_registered_until_disconnect(bind_gw):
    client, _, _ = bind_gw
    with client.websocket_connect("/ws/group/roomW"):
        assert gw.group_hub.counts("roomW")["ws"] == 1
    assert gw.group_hub.counts("roomW")["ws"] == 0


def test_group_hub_separate_from_chat_hub():
    from realtime import chat_hub
    assert gw.group_hub is not chat_hub


# ---------- internal/group_message ----------

def test_internal_group_message_broadcasts(bind_gw, mocker):
    client, _, _ = bind_gw
    bcast = mocker.patch.object(gw, "_broadcast", new=mocker.AsyncMock())
    r = client.post("/internal/group_message", json={"room_uid": "r1", "text": "x"})
    assert r.status_code == 200 and r.json()["ok"] is True
    bcast.assert_awaited_once()


@pytest.mark.parametrize("payload", [
    {"emojis": ["👍", "🔥", "❤️", "😁"]}, {"emojis": ["bad"]},
    {"emojis": [""]}, {"emojis": [1]}, {"emojis": [None]},
    {"emojis": None}, {"emojis": "👍"}, {"emoji": "bad"}, {"emoji": None},
])
def test_reaction_item_invalid_rejected_before_bus(bind_gw, mocker, payload):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        gw.ReactionItem(message_id=5, **payload)
    enqueue = mocker.patch.object(gw.reactions_bus, "enqueue", new=mocker.AsyncMock())
    client, _, _ = bind_gw
    assert client.post("/api/group/reactions", json={"items": [{"message_id": 5, **payload}]}).status_code == 422
    enqueue.assert_not_awaited()


@pytest.mark.parametrize("payload,expected", [
    ({"emojis": ["👍", "🔥", "❤️", "👍"]}, ["👍", "🔥", "❤️"]),
    ({"emoji": "👍"}, ["👍"]), ({"emoji": ""}, []),
    ({"emojis": [], "emoji": "👍"}, []), ({}, []),
])
def test_reactions_normalized_and_authenticated_user_used(bind_gw, mocker, payload, expected):
    client, _, _ = bind_gw
    enqueue = mocker.patch.object(gw.reactions_bus, "enqueue", new=mocker.AsyncMock(return_value="redis"))
    response = client.post("/api/group/reactions", json={"items": [{"message_id": 5, "user_id": 999, **payload}]})
    assert response.status_code == 200
    enqueue.assert_awaited_once_with(56, [{"message_id": 5, "emojis": expected}])


@pytest.mark.parametrize("code,exc", [(503, None), (200, OSError("offline"))])
def test_reaction_direct_delivery_failure_returns_503(bind_gw, mocker, code, exc):
    client, http, _ = bind_gw
    mocker.patch.object(gw.reactions_bus, "_redis", None)
    mocker.patch.object(gw.reactions_bus, "_http", http)
    mocker.patch.object(gw.reactions_bus, "_chats_url", "http://chats")
    http.post.return_value = _resp(mocker, {}, status=code)
    http.post.side_effect = exc
    response = client.post("/api/group/reactions", json={"items": [
        {"message_id": 5, "emojis": ["👍", "🔥", "❤️"]},
    ]})
    assert response.status_code == 503
    assert response.json()["detail"] == "reaction delivery failed"


@pytest.mark.parametrize("emoji", gw.reactions_bus.REACTION_EMOJI[64:])
def test_added_emoji_api_normalizes_and_uses_authenticated_user(bind_gw, mocker, emoji):
    client, _, _ = bind_gw
    enqueue = mocker.patch.object(gw.reactions_bus, "enqueue", new=mocker.AsyncMock(return_value="redis"))
    response = client.post("/api/group/reactions", json={"items": [
        {"message_id": 5, "user_id": 999, "emojis": [emoji, "👍", "🔥", emoji]},
    ]})
    assert response.status_code == 200
    enqueue.assert_awaited_once_with(56, [{"message_id": 5, "emojis": [emoji, "👍", "🔥"]}])


@pytest.mark.parametrize("emoji", ["0⃣", "0", "🤷‍♂", "🤦‍♂", "🤷♂️", "🤦♂️", "🫠"])
def test_non_whitelisted_sequences_rejected_before_bus(bind_gw, mocker, emoji):
    client, _, _ = bind_gw
    enqueue = mocker.patch.object(gw.reactions_bus, "enqueue", new=mocker.AsyncMock())
    response = client.post("/api/group/reactions", json={"items": [
        {"message_id": 5, "emojis": [emoji]},
    ]})
    assert response.status_code == 422
    enqueue.assert_not_awaited()


# ---------- ник автора ----------

def test_group_send_uses_display_name(bind_gw, mocker):
    client, http_mock, _ = bind_gw
    gw._get_display_name = mocker.AsyncMock(return_value="Чувачок")
    try:
        http_mock.post.return_value = _resp(mocker, {"ok": True, "id": 1})
        client.post("/api/group/room1/send", json={"message": "hi"},
                    headers={"X-Authentik-Name": "Павел Солдаткин".encode("utf-8")})
        assert http_mock.post.call_args.kwargs["json"]["username"] == "Чувачок"
    finally:
        gw._get_display_name = None


def test_group_send_without_nick_falls_back(bind_gw, mocker):
    client, http_mock, _ = bind_gw
    gw._get_display_name = mocker.AsyncMock(side_effect=RuntimeError("auth down"))
    try:
        http_mock.post.return_value = _resp(mocker, {"ok": True, "id": 1})
        client.post("/api/group/room1/send", json={"message": "hi"})
        assert http_mock.post.call_args.kwargs["json"]["username"] == "pavel"
    finally:
        gw._get_display_name = None
