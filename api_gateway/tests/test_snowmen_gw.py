"""events_gw POST /api/snowmen: user_id берём из сессии, тело клиента игнорируем.
_http и _get_current_user — моки, chats_service по сети не дёргаем.
"""
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import events_gw as gw

USER = {"user_id": 56, "username": "pavel"}


@pytest.fixture()
def gw_client(mocker):
    http = mocker.AsyncMock()
    http.post.return_value = mocker.Mock(status_code=200, text="")
    holder = {"user": USER}

    async def get_user(request):
        return holder["user"]

    gw.bind(http, "http://chats/", get_user)
    app = FastAPI()
    app.include_router(gw.router)
    yield TestClient(app), http, holder
    gw._http = gw._get_current_user = None


def test_forwards_session_user(gw_client):
    client, http, _ = gw_client
    r = client.post("/api/snowmen", json={"user_id": 1})
    assert r.status_code == 200 and r.json() == {"ok": True}
    http.post.assert_awaited_once_with("http://chats/snowmen", json={"user_id": 56}, timeout=5.0)


def test_requires_auth(gw_client):
    client, http, holder = gw_client
    holder["user"] = None
    assert client.post("/api/snowmen").status_code == 401
    http.post.assert_not_awaited()


def test_chats_error_is_502(gw_client, mocker):
    client, http, _ = gw_client
    http.post.return_value = mocker.Mock(status_code=500, text="boom")
    assert client.post("/api/snowmen").status_code == 502


def test_chats_unreachable_is_502(gw_client):
    client, http, _ = gw_client
    http.post.side_effect = httpx.ConnectError("down")
    assert client.post("/api/snowmen").status_code == 502


def test_not_bound_is_503():
    gw._http = gw._get_current_user = None
    app = FastAPI()
    app.include_router(gw.router)
    assert TestClient(app).post("/api/snowmen").status_code == 503
