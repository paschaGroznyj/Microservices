"""Страницы основного gateway без заголовков Authentik (вход по cookie/форме).

Раньше GET / без cookie падал с TemplateNotFound: welcome.html удалён в 9971009.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from jose import jwt

import app as gw

SECRET, ALG = "test-secret", "HS256"


class _Resp:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data


class FakeAuth:
    """Подменяет app.state.http_client: отвечает за auth_service."""

    def __init__(self):
        self.calls = []
        self.fail = set()

    async def post(self, url, **kw):
        self.calls.append(url)
        path = url.rsplit("/", 1)[-1]
        if path in self.fail:
            return _Resp(400, {"detail": f"{path} отклонён"})
        if path in ("login", "register-and-login", "guest-login"):
            return _Resp(200, {"access_token": _token("bob", 7)})
        if path == "authentik":
            return _Resp(200, {"user_id": 1})
        return _Resp(404, {})

    async def get(self, url, **kw):
        return _Resp(200, {})


def _token(sub, uid):
    exp = datetime.now(timezone.utc) + timedelta(days=14)
    return jwt.encode({"sub": sub, "user_id": uid, "exp": exp},
                      SECRET, algorithm=ALG)


@pytest.fixture
def client(monkeypatch):
    async def _no_discovery():
        # реальный discover_services ставит status каждому сервису
        for info in gw.SERVICES.values():
            info.setdefault("status", "down")

    # config мог импортироваться другим тестом раньше, без SECRET_KEY/ALGORITHM в env
    monkeypatch.setattr(gw, "SECRET_KEY", SECRET)
    monkeypatch.setattr(gw, "ALGORITHM", ALG)
    monkeypatch.setattr(gw, "discover_services", _no_discovery)
    fake = FakeAuth()
    c = TestClient(gw.app, follow_redirects=False)
    monkeypatch.setattr(gw.app.state, "http_client", fake, raising=False)
    c.fake = fake
    return c


def test_home_without_cookie_shows_login(client):
    r = client.get("/")
    assert r.status_code == 200
    assert 'action="/login-web"' in r.text
    assert 'action="/without-register-web"' in r.text


def test_login_and_register_pages(client):
    assert 'action="/login-web"' in client.get("/login-page").text
    assert 'action="/register-web"' in client.get("/register-page").text


@pytest.mark.parametrize("path,form", [
    ("/login-web", {"username": "bob", "password": "secret1"}),
    ("/register-web", {"username": "bob", "password": "secret1"}),
    ("/without-register-web", None),
])
def test_forms_set_cookie_for_14_days(client, path, form):
    r = client.post(path, data=form)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert "users_access_token=" in cookie
    assert f"Max-Age={14 * 24 * 3600}" in cookie


def test_guest_error_renders_login(client):
    client.fake.fail.add("guest-login")
    r = client.post("/without-register-web")
    assert r.status_code == 400
    assert "guest-login отклонён" in r.text
    assert 'action="/login-web"' in r.text


def test_cookie_user_gets_chat_and_auth_pages_redirect(client):
    client.cookies.set("users_access_token", _token("bob", 7))
    r = client.get("/")
    assert r.status_code == 200
    assert 'action="/login-web"' not in r.text
    assert client.get("/login-page").status_code == 303
    assert client.get("/register-page").status_code == 303
    # без заголовков Authentik gateway не ходит в /authentik
    assert not any(u.endswith("/authentik") for u in client.fake.calls)


def test_status_returns_json(client):
    r = client.get("/status")
    assert r.status_code == 200
    assert r.json()["gateway"] == "healthy"
