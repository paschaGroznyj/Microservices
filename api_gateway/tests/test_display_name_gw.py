"""gw_shared/display_name_gw: user_id из сессии, ошибки auth_service не ломают отправку."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import asyncio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gw_shared import display_name_gw as dgw  # noqa: E402


@pytest.fixture
def env():
    up = MagicMock()
    up.post = AsyncMock(return_value=httpx.Response(200, json={"display_name": "Ник", "username": "ivanov-1"}))
    state = {"user": {"user_id": 5, "username": "ivanov-1"}}
    dgw.bind(get_client=lambda: up, auth_url="http://auth/",
             get_user=AsyncMock(side_effect=lambda r: state["user"]))
    app = FastAPI(); app.include_router(dgw.router)
    return TestClient(app), up, state


def test_set_uses_session_user_id(env):
    c, up, _ = env
    r = c.post("/api/profile/display-name", json={"display_name": "Ник", "user_id": 1})
    assert r.status_code == 200 and r.json()["display_name"] == "Ник"
    url, = up.post.call_args.args
    assert url == "http://auth/profile/display-name/set"
    assert up.post.call_args.kwargs["json"] == {"user_id": 5, "display_name": "Ник"}


def test_set_unauthenticated(env):
    c, up, state = env
    state["user"] = None
    assert c.post("/api/profile/display-name", json={"display_name": "Ник"}).status_code == 401
    up.post.assert_not_awaited()


@pytest.mark.parametrize("status", [400, 409])
def test_set_passes_client_errors(env, status):
    c, up, _ = env
    up.post.return_value = httpx.Response(status, json={"detail": "Этот ник уже занят"})
    r = c.post("/api/profile/display-name", json={"display_name": "Ник"})
    assert r.status_code == status and r.json()["detail"] == "Этот ник уже занят"


def test_set_auth_down_is_502(env):
    c, up, _ = env
    up.post.side_effect = httpx.ConnectError("down")
    assert c.post("/api/profile/display-name", json={"display_name": "Ник"}).status_code == 502


def test_get_display_name(env):
    _, up, _ = env
    up.post.return_value = httpx.Response(200, json={"display_name": "Ник"})
    assert asyncio.run(dgw.get_display_name({"user_id": 5})) == "Ник"
    up.post.return_value = httpx.Response(200, json={"display_name": None})
    assert asyncio.run(dgw.get_display_name({"user_id": 5})) is None


@pytest.mark.parametrize("exc", [httpx.ConnectError("x"), httpx.ReadTimeout("x")])
def test_get_display_name_auth_down_returns_none(env, exc):
    _, up, _ = env
    up.post.side_effect = exc
    assert asyncio.run(dgw.get_display_name({"user_id": 5})) is None


def test_get_display_name_skips_bad_user(env):
    _, up, _ = env
    assert asyncio.run(dgw.get_display_name({"user_id": None})) is None
    assert asyncio.run(dgw.get_display_name(None)) is None
    up.post.assert_not_awaited()
