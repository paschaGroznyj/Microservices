"""year_review_gw.py: доступ к итогам по YEAR_REVIEW_OPEN_AT и роли. chats_service — мок."""
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import year_review_gw as yr

USER = {"user_id": 7, "username": "ivan"}
ADMIN = {"user_id": 1, "username": "boss"}
UTC = timezone.utc
FUTURE = "2099-01-01T00:00:00+03:00"
PAST = "2020-01-01T00:00:00+03:00"


class R:
    def __init__(self, js, code=200):
        self._js, self.status_code, self.text = js, code, ""

    def json(self):
        return self._js


class Http:
    def __init__(self):
        self.calls = []

    async def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return R({"year": 2026, "story": [], "uid": params["user_id"]})


@pytest.fixture
def client(monkeypatch):
    state = {"user": USER}
    http = Http()

    async def cur(_req):
        return state["user"]

    yr.bind(http, "http://chats/", cur, ["boss"])
    yr._parse_open_at.cache_clear()
    app = FastAPI()
    app.include_router(yr.router)

    def make(user, open_at=None):
        state["user"] = user
        if open_at is None:
            monkeypatch.delenv(yr.OPEN_AT_ENV, raising=False)
        else:
            monkeypatch.setenv(yr.OPEN_AT_ENV, open_at)
        return TestClient(app)

    make.http = http
    return make


@pytest.mark.parametrize("raw", [
    "2026-12-31T00:00:00+03:00",
    "2026-12-31T00:00+03:00",
    "2026-12-31 00:00",          # без пояса — МСК
    "2026-12-31",
    "2026-12-30T21:00:00Z",
    "  2026-12-31T00:00+03:00  ",
])
def test_parse_open_at(raw):
    yr._parse_open_at.cache_clear()
    assert yr._parse_open_at(raw) == datetime(2026, 12, 30, 21, 0, tzinfo=UTC)


@pytest.mark.parametrize("raw", ["", "   ", "завтра", "31.12.2026", "2026-13-01"])
def test_parse_open_at_bad_is_none(raw):
    yr._parse_open_at.cache_clear()
    assert yr._parse_open_at(raw) is None


def test_access_edges(monkeypatch):
    yr.bind(None, "http://chats", None, ["boss"])
    monkeypatch.setenv(yr.OPEN_AT_ENV, "2026-12-31T00:00+03:00")
    yr._parse_open_at.cache_clear()
    at = datetime(2026, 12, 30, 21, 0, tzinfo=UTC)
    before = datetime(2026, 12, 30, 20, 59, 30, tzinfo=UTC)
    assert yr.access(USER, before) == {"available": False, "preview": False,
                                       "open_at": "2026-12-31T00:00:00+03:00", "opens_in": 30}
    assert yr.access(ADMIN, before)["available"] is True
    assert yr.access(ADMIN, before)["preview"] is True
    assert yr.access(USER, at) == {"available": True, "preview": False,
                                   "open_at": "2026-12-31T00:00:00+03:00", "opens_in": None}
    assert yr.access(ADMIN, at)["preview"] is False
    assert yr.access(None, before)["available"] is False


def test_empty_env_admin_only(client):
    c = client(USER)
    assert c.get("/api/year-review/status").json() == {"available": False, "preview": False, "open_at": None, "opens_in": None}
    assert c.get("/api/year-review").status_code == 403
    c = client(ADMIN)
    assert c.get("/api/year-review/status").json() == {"available": True, "preview": True, "open_at": None, "opens_in": None}
    r = c.get("/api/year-review?year=2026")
    assert r.status_code == 200 and r.json()["uid"] == 1


def test_bad_env_admin_only(client, caplog):
    c = client(USER, "завтра")
    with caplog.at_level("WARNING"):
        assert c.get("/api/year-review/status").json()["available"] is False
    assert any("YEAR_REVIEW_OPEN_AT" in m for m in caplog.messages)
    assert c.get("/api/year-review").status_code == 403
    assert client(ADMIN, "завтра").get("/api/year-review").status_code == 200


def test_before_launch(client):
    c = client(USER, FUTURE)
    s = c.get("/api/year-review/status")
    assert s.headers["cache-control"].startswith("no-store")
    js = s.json()
    assert js["available"] is False and js["preview"] is False and js["opens_in"] > 0
    assert js["open_at"] == "2099-01-01T00:00:00+03:00"
    n = len(client.http.calls)
    r = c.get("/api/year-review")
    assert r.status_code == 403 and r.json()["detail"] == "Итоги года ещё не открыты"
    assert len(client.http.calls) == n      # в chats_service не ходили
    a = client(ADMIN, FUTURE)
    assert a.get("/api/year-review/status").json()["preview"] is True
    assert a.get("/api/year-review").status_code == 200


def test_after_launch(client):
    c = client(USER, PAST)
    assert c.get("/api/year-review/status").json() == {"available": True, "preview": False,
                                                        "open_at": "2020-01-01T00:00:00+03:00", "opens_in": None}
    r = c.get("/api/year-review")
    assert r.status_code == 200 and r.json()["uid"] == 7
    assert client.http.calls[-1] == ("http://chats/year-review", {"user_id": 7})


def test_unauthenticated(client):
    c = client(None, PAST)
    assert c.get("/api/year-review/status").status_code == 401
    assert c.get("/api/year-review").status_code == 401


def test_not_bound():
    yr.bind(None, "", None)
    app = FastAPI()
    app.include_router(yr.router)
    assert TestClient(app).get("/api/year-review/status").status_code == 503
