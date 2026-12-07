"""create_workspace: в автотриггере UID и реестр — на автора триггера, не на user_id=0."""
import asyncio
import contextvars

import pytest

from agent.tools.sandbox import tool_execute_sandbox as sb


class _DB:
    pool = object()

    def __init__(self):
        self.uid_calls, self.reg_calls = [], []

    async def get_or_create_sandbox_uid(self, user_id):
        self.uid_calls.append(user_id)
        return 10000 + int(user_id) % 1000

    async def register_editor_workspace(self, user_id, workspace_id, chat_id=None, title=None):
        self.reg_calls.append((user_id, workspace_id))
        return {}


class _Agent:
    def __init__(self, ctx):
        self._request_ctx = contextvars.ContextVar("ctx", default=None)
        self._request_ctx.set(ctx)
        self.db = _DB()
        self.current_chat_id = "c1"

    def _ctx_get(self, key, default=None):
        return (self._request_ctx.get() or {}).get(key, default)


def _run(ctx, monkeypatch):
    sent = []

    async def fake_call(method, path, **kw):
        sent.append(kw.get("json"))
        return {"workspace_id": "ws0000000001"}

    monkeypatch.setattr(sb, "_call_sandbox_endpoint", fake_call)
    agent = _Agent(ctx)
    tool = {t.name: t for t in sb.make_sandbox_execute_tool(agent)}["create_workspace"]
    out = asyncio.run(tool.ainvoke({"title": "t"}))
    return agent.db, sent, str(out)


def test_trigger_uses_author(monkeypatch):
    db, sent, _ = _run({"user_id": 0, "initiated": True, "ws_owner_id": 12239, "chat_id": "c1"}, monkeypatch)
    assert db.uid_calls == [12239]
    assert db.reg_calls == [(12239, "ws0000000001")]
    assert sent == [{"uid": 10239}]


def test_trigger_without_author_refused(monkeypatch):
    db, sent, out = _run({"user_id": 0, "initiated": True, "chat_id": "c1"}, monkeypatch)
    assert sent == [] and db.uid_calls == [] and db.reg_calls == []
    assert "'ok': False" in out


def test_regular_request_unchanged(monkeypatch):
    db, sent, _ = _run({"user_id": 56, "chat_id": "c1"}, monkeypatch)
    assert db.uid_calls == [56] and db.reg_calls == [(56, "ws0000000001")]
