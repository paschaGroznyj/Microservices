"""Палитра пользователя: подстановка в chat.html из БД и проверка PUT /api/preferences.

Раньше цвет жил только в localStorage браузера: GET /api/preferences никто
не вызывал, и на другом браузере профиль открывался в цвете по умолчанию.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from jose import jwt

import app as gw
from gw_shared import prefs_gw

SECRET, ALG = "test-secret", "HS256"


class _Resp:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data


class FakeAuth:
    def __init__(self):
        self.calls = []
        self.palette = {"--accent": "#2a6fdb"}
        self.down = False

    async def post(self, url, json=None, **kw):
        self.calls.append((url.rsplit("/", 1)[-1], json))
        if self.down:
            raise gw.httpx.ConnectError("auth down")
        if url.endswith("/profile/preferences/get"):
            return _Resp(200, {"palette": self.palette, "extra": {}})
        if url.endswith("/profile/preferences/set"):
            return _Resp(200, {"palette": json.get("palette") or {}, "extra": {}})
        return _Resp(404, {})

    async def get(self, url, **kw):
        return _Resp(200, {})


@pytest.fixture
def client(monkeypatch):
    async def _no_discovery():
        for info in gw.SERVICES.values():
            info.setdefault("status", "down")

    monkeypatch.setattr(gw, "SECRET_KEY", SECRET)
    monkeypatch.setattr(gw, "ALGORITHM", ALG)
    monkeypatch.setattr(gw, "discover_services", _no_discovery)
    fake = FakeAuth()
    c = TestClient(gw.app, follow_redirects=False)
    monkeypatch.setattr(gw.app.state, "http_client", fake, raising=False)
    exp = datetime.now(timezone.utc) + timedelta(days=1)
    c.cookies.set("users_access_token",
                  jwt.encode({"sub": "bob", "user_id": 7, "exp": exp}, SECRET, algorithm=ALG))
    c.fake = fake
    return c


def test_clean_palette_keeps_only_valid_accent():
    assert prefs_gw.clean_palette({"--accent": "#2A6fdb", "x": 1}) == {"--accent": "#2A6fdb"}
    assert prefs_gw.clean_palette({"--accent": "red"}) == {}
    assert prefs_gw.clean_palette({}) == {}
    assert prefs_gw.clean_palette("nope") is None


@pytest.mark.parametrize("bad", [
    "#123456", [], {"--accent": "#12345"}, {"--accent": "#123456", "--bg": "#000000"},
    {"--accent": "</script>"},
])
def test_validate_rejects_garbage(bad):
    with pytest.raises(ValueError):
        prefs_gw.validate_palette_input(bad)


def test_home_renders_saved_palette_and_uid(client):
    html = client.get("/").text
    assert 'window.__USER_PALETTE__ = {"--accent": "#2a6fdb"};' in html
    assert "window.__USER_ID__ = 7;" in html
    assert html.index("__USER_PALETTE__") < html.index("<script src=\"/static/js/palette.js")
    assert ("get", {"user_id": 7}) in client.fake.calls


def test_home_with_default_palette_renders_empty_object(client):
    client.fake.palette = {}
    assert "window.__USER_PALETTE__ = {};" in client.get("/").text


def test_home_survives_auth_outage(client):
    client.fake.down = True
    r = client.get("/")
    # get_current_user по cookie не ходит в auth, значит страница открывается
    assert r.status_code == 200
    assert "window.__USER_PALETTE__ = null;" in r.text


def test_home_drops_unsafe_value_from_db(client):
    client.fake.palette = {"--accent": "</script><script>alert(1)</script>"}
    html = client.get("/").text
    assert "window.__USER_PALETTE__ = {};" in html
    assert "alert(1)" not in html


def test_put_valid_palette_is_forwarded(client):
    r = client.put("/api/preferences", json={"palette": {"--accent": "#2a6fdb"}})
    assert r.status_code == 200
    assert ("set", {"user_id": 7, "palette": {"--accent": "#2a6fdb"}}) in client.fake.calls


def test_put_reset_is_forwarded(client):
    assert client.put("/api/preferences", json={"palette": {}}).status_code == 200
    assert ("set", {"user_id": 7, "palette": {}}) in client.fake.calls


def test_put_invalid_palette_is_rejected_before_auth(client):
    r = client.put("/api/preferences", json={"palette": {"--accent": "url(x)"}})
    assert r.status_code == 400
    assert not [c for c in client.fake.calls if c[0] == "set"]
