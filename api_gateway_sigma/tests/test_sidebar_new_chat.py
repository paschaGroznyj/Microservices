"""Плашка «Агент работает» для нового чата и ветки.

/api/chats/running отвечает только про id из sidebar:ids:{username}, а туда
попадали лишь чаты из /api/chats/page. Новый чат (id генерит фронт) и ветка
появлялись в сайдбаре локально, и опрос гасил плашку до первого ответа агента.
"""
import asyncio
import importlib
import inspect
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def gw(monkeypatch):
    import cache_bust
    static_files = cache_bust.CacheBustStaticFiles
    static_dir = Path(__file__).resolve().parents[2] / "api_gateway" / "static"
    with monkeypatch.context() as patch:
        patch.setattr(cache_bust, "CacheBustStaticFiles", lambda **kw: static_files(
            **{**kw, "directory": static_dir}))
        module = importlib.import_module("api_gateway_sigma.app")
    monkeypatch.setattr(module, "get_current_user", AsyncMock(
        return_value={"username": "tester", "user_id": 7}))
    module._remember_mock = AsyncMock()
    monkeypatch.setattr(module.run_status, "remember_sidebar_ids", module._remember_mock)
    return module


def run(coro):
    return asyncio.run(coro)


def _resp(status, body):
    r = Mock()
    r.status_code = status
    r.json = Mock(return_value=body)
    r.content = b"{}"
    return r


def _request(body):
    req = Mock()
    req.json = AsyncMock(return_value=body)
    req.headers = {}
    req.cookies = {}
    req.client = None
    return req


@pytest.mark.parametrize("route,args,body", [
    ("fork_chat", ("parent-1",), {"point": "msg-1"}),
    ("create_new_chat", (), {}),
])
def test_new_chat_and_fork_join_sidebar_set(gw, monkeypatch, route, args, body):
    client = Mock()
    client.post = AsyncMock(return_value=_resp(200, {"chat_id": "new-42"}))
    monkeypatch.setattr(gw.app.state, "http_client", client, raising=False)
    run(getattr(gw, route)(*args, _request(body)))
    gw._remember_mock.assert_awaited_once_with("tester", ["new-42"])


def test_failed_fork_does_not_touch_sidebar_set(gw, monkeypatch):
    client = Mock()
    client.post = AsyncMock(return_value=_resp(404, {"detail": "nope"}))
    monkeypatch.setattr(gw.app.state, "http_client", client, raising=False)
    run(gw.fork_chat("parent-1", _request({"point": "msg-1"})))
    gw._remember_mock.assert_not_awaited()


def test_send_message_remembers_chat_before_running_flag(gw):
    src = inspect.getsource(gw.send_message)
    i = src.index('run_status.remember_sidebar_ids(user["username"], [data["chat_id"]])')
    assert i < src.index("run_status.mark_running(")
