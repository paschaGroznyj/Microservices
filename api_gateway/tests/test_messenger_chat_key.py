"""Ключ Cloud.ru личного TG/MAX-чата из веба: только владелец, только личный чат, имя как у бота."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gw_shared import secrets_gw  # noqa: E402

KEY = "k" * 40
CHATS = {"tg": [{"chat_id": "123", "chat_type": "private"}, {"chat_id": "-100500", "chat_type": "group"}],
         "max": [{"chat_id": "777", "chat_type": "private"}]}


@pytest.fixture
def env():
    up = MagicMock()

    async def get(url, params=None, timeout=None):
        assert params == {"added_by_user_id": 5}
        plat = url.rsplit("/", 2)[-2]
        return httpx.Response(200, json={"chats": CHATS[plat]})

    up.get = AsyncMock(side_effect=get)
    up.post = AsyncMock(return_value=httpx.Response(200, json={
        "items": [{"provider": "cloudru", "name": "tg_123", "last4": "kkkk"},
                  {"provider": "cloudru", "name": "default", "last4": "dddd"}],
        "last4": "kkkk", "checked": True}))
    secrets_gw.bind(get_client=lambda: up, auth_url="http://auth", chats_url="http://chats/",
                    get_user=AsyncMock(return_value={"user_id": 5}))
    app = FastAPI(); app.include_router(secrets_gw.router)
    return TestClient(app), up


def test_put_saves_under_chat_name(env):
    c, up = env
    r = c.put("/api/messengers/tg/chats/123/key", json={"secret": KEY, "name": "default", "user_id": 9})
    assert r.status_code == 200
    assert up.get.await_args.args[0] == "http://chats/tg/chats"
    url, kw = up.post.await_args.args[0], up.post.await_args.kwargs
    assert url == "http://auth/profile/secrets/set"
    assert kw["json"] == {"user_id": 5, "provider": "cloudru", "name": "tg_123", "secret": KEY}


def test_get_returns_only_this_chat(env):
    c, _ = env
    r = c.get("/api/messengers/tg/chats/123/key")
    assert r.status_code == 200 and r.json() == {"item": {"provider": "cloudru", "name": "tg_123", "last4": "kkkk"}}
    assert r.headers["cache-control"] == "no-store"


def test_max_delete(env):
    c, up = env
    assert c.delete("/api/messengers/max/chats/777/key").status_code == 200
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, "provider": "cloudru", "name": "max_777"}


def test_group_chat_key_allowed(env):
    c, up = env
    r = c.put("/api/messengers/tg/chats/-100500/key", json={"secret": KEY})
    assert r.status_code == 200
    url, kw = up.post.await_args.args[0], up.post.await_args.kwargs
    assert url == "http://auth/profile/secrets/set"
    assert kw["json"] == {"user_id": 5, "provider": "cloudru", "name": "tg_-100500", "secret": KEY}


@pytest.mark.parametrize("plat,cid,code", [("tg", "999", 404), ("tg", "-100999", 404),
                                           ("vk", "123", 404), ("tg", "1;drop", 404)])
def test_foreign_or_bad(env, plat, cid, code):
    c, up = env
    assert c.put(f"/api/messengers/{plat}/chats/{cid}/key", json={"secret": KEY}).status_code == code
    up.post.assert_not_called()


def test_empty_secret(env):
    c, up = env
    assert c.put("/api/messengers/tg/chats/123/key", json={"secret": " "}).status_code == 400
    up.post.assert_not_called()


def test_unauthenticated(env):
    c, up = env
    secrets_gw._get_user = AsyncMock(return_value=None)
    assert c.get("/api/messengers/tg/chats/123/key").status_code == 401
    up.get.assert_not_called()
