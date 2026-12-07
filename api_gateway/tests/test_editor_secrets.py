"""Секреты области в editor_gw: владелец, readonly, наружу только имя и last4."""
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import editor_gw as eg

USER = {"user_id": 56, "username": "pavel"}
KEY = "sk-live-0123456789abcdef"


def _resp(data=None, status=200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    return r


@pytest.fixture
def make():
    def _make(readonly=False, user=USER, owns=True):
        http = AsyncMock()
        http.get.return_value = _resp({"owns": owns})
        async def get_user(request):
            return user
        eg.bind(http, "http://chats", "http://sandbox", get_user, None, readonly=readonly)
        app = FastAPI()
        app.include_router(eg.router)
        return TestClient(app), http
    yield _make
    eg.bind(None, None, None, None, None)


def _owns_then(http, sandbox_resp):
    async def get(url, **kw):
        return _resp({"owns": True}) if "chats" in url else sandbox_resp
    http.get.side_effect = get


def test_list_returns_only_name_and_last4(make):
    c, http = make()
    _owns_then(http, _resp({"secrets": [{"name": "K", "last4": "cdef", "value": KEY}]}))
    r = c.get("/api/editor/secrets", params={"workspace_id": "ws1"})
    assert r.status_code == 200
    assert r.json()["secrets"] == [{"name": "K", "last4": "cdef"}]
    assert KEY not in r.text
    assert r.headers["cache-control"] == "no-store"


def test_set_forwards_value_and_hides_it(make):
    c, http = make()
    http.put.return_value = _resp({"secrets": [{"name": "K", "last4": "cdef"}], "value": KEY})
    r = c.put("/api/editor/secrets", json={"workspace_id": "ws1", "name": "K", "value": KEY})
    assert r.status_code == 200 and KEY not in r.text
    url, kw = http.put.call_args.args[0], http.put.call_args.kwargs
    assert url == "http://sandbox/workspace/ws1/secrets"
    assert kw["json"] == {"name": "K", "value": KEY}


def test_delete(make):
    c, http = make()
    http.delete.return_value = _resp({"deleted": True, "secrets": []})
    r = c.delete("/api/editor/secrets", params={"workspace_id": "ws1", "name": "K"})
    assert r.json()["deleted"] is True
    assert http.delete.call_args.args[0] == "http://sandbox/workspace/ws1/secrets/K"


def test_foreign_workspace_denied(make):
    c, http = make(owns=False)
    assert c.get("/api/editor/secrets", params={"workspace_id": "ws1"}).status_code == 403
    r = c.put("/api/editor/secrets", json={"workspace_id": "ws1", "name": "K", "value": KEY})
    assert r.status_code == 403
    http.put.assert_not_called()


def test_unauthorized(make):
    c, _ = make(user=None)
    assert c.get("/api/editor/secrets", params={"workspace_id": "ws1"}).status_code == 401


def test_readonly_blocks_writes(make):
    c, http = make(readonly=True)
    r = c.put("/api/editor/secrets", json={"workspace_id": "ws1", "name": "K", "value": KEY})
    assert r.status_code == 403
    assert c.delete("/api/editor/secrets", params={"workspace_id": "ws1", "name": "K"}).status_code == 403
    http.put.assert_not_called()
    http.delete.assert_not_called()


@pytest.mark.parametrize("name", ["1A", "A-B", "", "A" * 65, "../x"])
def test_bad_name(make, name):
    c, http = make()
    r = c.put("/api/editor/secrets", json={"workspace_id": "ws1", "name": name, "value": "v"})
    assert r.status_code == 400
    http.put.assert_not_called()


def test_bad_workspace_id(make):
    c, http = make()
    assert c.get("/api/editor/secrets", params={"workspace_id": "../x"}).status_code == 400


def test_sandbox_error_mapped(make):
    c, http = make()
    http.put.return_value = _resp({"detail": "Имя PATH зарезервировано песочницей"}, status=400)
    r = c.put("/api/editor/secrets", json={"workspace_id": "ws1", "name": "PATH", "value": "v"})
    assert r.status_code == 400 and "зарезервировано" in r.text
    http.put.return_value = _resp({}, status=500)
    r = c.put("/api/editor/secrets", json={"workspace_id": "ws1", "name": "K", "value": "v"})
    assert r.status_code == 502
