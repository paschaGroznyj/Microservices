"""Тул send_push_notification: проверка админа по контексту и мост в chats_service."""
import asyncio
import contextvars
import json

import httpx

from app.agent.core.config import ADMINS_BY_USER_ID
from app.agent.tools.notifications.tool_send_push import make_send_push_tool


class Agent:
    def __init__(self, ctx):
        self._request_ctx = contextvars.ContextVar("t", default=None)
        self._request_ctx.set(ctx)


def build(ctx, handler):
    calls = []

    def h(req):
        calls.append(json.loads(req.content))
        return handler(req)
    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(h), base_url="http://cs")
    return make_send_push_tool(Agent(ctx), chats_url="http://cs", client_factory=factory), calls


def admin_ctx():
    return {"user_id": 56, "media_key_owner": {"is_admin": True}}


def run(t, **kw):
    return asyncio.run(t.ainvoke(kw))


def test_non_admin_forbidden_without_http():
    t, calls = build({"user_id": 777, "media_key_owner": {"is_admin": False}}, lambda r: httpx.Response(200, json={}))
    r = run(t, text="hi", user_id=5)
    assert r["status"] == "forbidden" and calls == []


def test_admin_passes_body_and_actor():
    t, calls = build(admin_ctx(), lambda r: httpx.Response(200, json={"ok": False, "status": "notify_disabled"}))
    r = run(t, text="hi", user_id=5, title="T")
    assert r == {"ok": False, "status": "notify_disabled"}
    assert calls == [{"text": "hi", "title": "T", "url": "/", "all_users": False, "user_id": 5,
                      "confirm": False, "actor_user_id": 56}]


def test_bad_request_detail_returned():
    t, _ = build(admin_ctx(), lambda r: httpx.Response(400, json={"detail": "укажи ровно одно: user_id или all_users=true"}))
    r = run(t, text="hi")
    assert r["status"] == "bad_request" and "ровно одно" in r["error"]


def test_chats_down():
    def boom(r):
        raise httpx.ConnectError("refused")
    t, _ = build(admin_ctx(), boom)
    assert run(t, text="hi", all_users=True)["status"] == "error"


def test_tool_in_admin_category():
    from app.agent.core.settings import ADMIN_ONLY_CATEGORIES, TOOLS_SETTINGS
    assert "send_push_notification" in TOOLS_SETTINGS["admin"] and "admin" in ADMIN_ONLY_CATEGORIES
