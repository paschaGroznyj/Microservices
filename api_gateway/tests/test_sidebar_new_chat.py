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
    module = importlib.import_module("app")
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


@pytest.mark.parametrize("body,expected", [
    ({}, {}),
    ({"chat_id": "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b", "mini_agent_type": "teal",
      "mini_agent_name": "VegaLux", "user_id": 1, "gateway_target": "telegram"},
     {"chat_id": "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b", "mini_agent_type": "teal",
      "mini_agent_name": "VegaLux"}),
    (["not", "an", "object"], {}),
])
def test_new_chat_forwards_only_client_proposal(gw, monkeypatch, body, expected):
    client = Mock()
    client.post = AsyncMock(return_value=_resp(200, {"chat_id": "new-42"}))
    monkeypatch.setattr(gw.app.state, "http_client", client, raising=False)
    run(gw.create_new_chat(_request(body)))
    sent = client.post.await_args.kwargs["json"]
    # Владельца и цель задаёт шлюз; из тела берутся только id и личность.
    assert sent == {"user_id": 7, "type_agent": "pm", "gateway_target": "main", **expected}
