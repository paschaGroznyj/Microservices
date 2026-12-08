"""gw_shared/password_gw: user_id только из сессии, только JSON, пароли не логируются."""
import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gw_shared import password_gw  # noqa: E402

BODY = {"current_password": "oldSecret9", "new_password": "newSecret9"}


@pytest.fixture
def env():
    upstream = MagicMock()
    upstream.post = AsyncMock(return_value=httpx.Response(200, json={"ok": True}))
    state = {"user": {"user_id": 5, "username": "ivanov-1"}}
    password_gw.bind(get_client=lambda: upstream, auth_url="http://auth/",
                     get_user=AsyncMock(side_effect=lambda r: state["user"]))
    app = FastAPI(); app.include_router(password_gw.router)
    return TestClient(app), upstream, state


def test_change_uses_session_user(env, caplog):
    c, up, _ = env
    caplog.set_level(logging.DEBUG)
    r = c.post("/api/profile/password", json={**BODY, "user_id": 999})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert r.headers["cache-control"] == "no-store"
    assert up.post.await_args.args[0] == "http://auth/profile/password/change"
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, **BODY}
    assert "oldSecret9" not in caplog.text and "newSecret9" not in caplog.text


def test_status(env):
    c, up, _ = env
    up.post.return_value = httpx.Response(200, json={"username": "ivanov-1", "has_password": True})
    r = c.get("/api/profile/password")
    assert r.json()["has_password"] is True
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, "sso": False}


def test_unauthenticated(env):
    c, up, state = env
    state["user"] = None
    assert c.get("/api/profile/password").status_code == 401
    assert c.post("/api/profile/password", json=BODY).status_code == 401
    up.post.assert_not_called()


def test_form_post_rejected(env):
    c, up, _ = env
    r = c.post("/api/profile/password", data=BODY)
    assert r.status_code == 415
    up.post.assert_not_called()


@pytest.mark.parametrize("body,field", [
    ({"new_password": "newSecret9"}, "current_password"),
    ({"current_password": "x", "new_password": 5}, "new_password"),
])
def test_missing_fields(env, body, field):
    c, up, _ = env
    r = c.post("/api/profile/password", json=body)
    assert r.status_code == 400 and r.json()["field"] == field
    up.post.assert_not_called()


def test_too_large(env):
    c, up, _ = env
    r = c.post("/api/profile/password", json={**BODY, "pad": "x" * 2000})
    assert r.status_code == 413
    up.post.assert_not_called()


def test_upstream_errors_pass_through(env):
    c, up, _ = env
    up.post.return_value = httpx.Response(401, json={"detail": "Текущий пароль неверный",
                                                     "code": "wrong_password", "field": "current_password"})
    r = c.post("/api/profile/password", json=BODY)
    assert r.status_code == 401 and r.json()["field"] == "current_password"


@pytest.mark.parametrize("resp", ["exc", 500, "html"])
def test_auth_down(env, resp):
    c, up, _ = env
    if resp == "exc":
        up.post.side_effect = httpx.ConnectError("boom")
    elif resp == 500:
        up.post.return_value = httpx.Response(500, json={"detail": "x"})
    else:
        up.post.return_value = httpx.Response(200, text="<html>")
    r = c.post("/api/profile/password", json=BODY)
    assert r.status_code == 502 and r.json()["code"] == "auth_down"


# ── Заголовки Authentik: get_user вернул source="authentik"
def test_status_passes_sso(env):
    c, up, state = env
    up.post.return_value = httpx.Response(200, json={"username": "ivanov", "has_password": False,
                                                     "need_current": False, "can_change": True})
    c.get("/api/profile/password")
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, "sso": False}
    state["user"] = {"user_id": 5, "username": "ivanov", "source": "authentik"}
    c.get("/api/profile/password")
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, "sso": True}


def test_change_sso_drops_current(env, caplog):
    c, up, state = env
    caplog.set_level(logging.DEBUG)
    state["user"] = {"user_id": 5, "username": "ivanov", "source": "authentik"}
    r = c.post("/api/profile/password", json={"new_password": "newSecret9"})
    assert r.status_code == 200
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, "sso": True, "new_password": "newSecret9"}
    c.post("/api/profile/password", json=BODY)
    assert up.post.await_args.kwargs["json"] == {"user_id": 5, "sso": True, "new_password": "newSecret9"}
    assert "newSecret9" not in caplog.text


def test_change_cookie_session_needs_current(env):
    c, up, state = env
    state["user"] = {"user_id": 5, "username": "ivanov", "source": "internal"}
    r = c.post("/api/profile/password", json={"new_password": "newSecret9", "sso": True})
    assert r.status_code == 400 and r.json()["code"] == "current_required"
    up.post.assert_not_called()
