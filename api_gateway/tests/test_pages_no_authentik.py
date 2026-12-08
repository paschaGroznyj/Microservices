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
        self.reply = {}

    async def post(self, url, **kw):
        self.calls.append(url)
        path = url.rsplit("/", 1)[-1]
        if path in self.reply:
            return _Resp(*self.reply[path])
        if path in self.fail:
            return _Resp(400, {"detail": f"{path} отклонён"})
        if path == "register":
            return _Resp(200, {"user_id": 7})
        if path in ("login", "register-and-login"):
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
    assert "without-register" not in r.text  # гостевого входа нет


def _open_pane(html):
    """Какая панель открыта: у закрытой стоит атрибут hidden."""
    login = 'data-pane="login" hidden' not in html
    reg = 'data-pane="register" hidden' not in html
    assert login != reg
    return "login" if login else "register"


@pytest.mark.parametrize("path,mode", [("/login-page", "login"), ("/register-page", "register")])
def test_one_page_with_both_forms(client, path, mode):
    html = client.get(path + "?u=bob-123").text
    assert 'action="/login-web"' in html and 'action="/register-web"' in html
    assert _open_pane(html) == mode
    assert 'id="login-username"' in html and 'id="reg-username"' in html
    assert html.count('value="bob-123"') == 2  # логин подставлен в обе формы


def test_error_marks_only_open_form(client):
    client.fake.reply["login"] = (401, {"detail": "Неверный пароль",
                                        "code": "wrong_password", "field": "password"})
    html = client.post("/login-web", data={"username": "bob-123", "password": "x"}).text
    assert _open_pane(html) == "login"
    assert html.count('aria-invalid="true"') == 1


def test_login_sets_cookie_for_14_days(client):
    r = client.post("/login-web", data={"username": "bob-123", "password": "secret1"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert "users_access_token=" in cookie
    assert f"Max-Age={14 * 24 * 3600}" in cookie


def test_register_redirects_to_login_without_cookie(client):
    r = client.post("/register-web", data={"username": "bob-123", "password": "secret1"})
    assert r.status_code == 303
    assert r.headers["location"] == "/login-page?u=bob-123&registered=1"
    assert "set-cookie" not in r.headers
    page = client.get(r.headers["location"]).text
    assert 'value="bob-123"' in page and "Аккаунт создан" in page


def test_register_json_for_fetch(client):
    r = client.post("/register-web", data={"username": "bob-123", "password": "secret1"},
                    headers={"X-Requested-With": "fetch"})
    assert r.json() == {"ok": True, "redirect": "/login-page?u=bob-123&registered=1"}


def test_register_rejects_cyrillic_before_auth(client):
    r = client.post("/register-web", data={"username": "боб-123", "password": "secret1"},
                    headers={"X-Requested-With": "fetch"})
    assert r.status_code == 400 and r.json()["field"] == "username"
    assert not client.fake.calls


def test_login_error_passes_field_and_code(client):
    client.fake.reply["login"] = (401, {"detail": "Неверный пароль",
                                        "code": "wrong_password", "field": "password"})
    r = client.post("/login-web", data={"username": "bob-123", "password": "x"},
                    headers={"X-Requested-With": "fetch"})
    assert r.status_code == 401
    assert r.json() == {"ok": False, "error": "Неверный пароль",
                        "field": "password", "code": "wrong_password"}


def test_auth_down_is_503_with_clear_text(client):
    client.fake.reply["login"] = (502, {})
    r = client.post("/login-web", data={"username": "bob-123", "password": "x"})
    assert r.status_code == 503 and "не отвечает" in r.text


def test_guest_routes_lead_to_register(client):
    for m in (client.get, client.post):
        r = m("/without-register-page")
        assert r.status_code == 303 and r.headers["location"] == "/register-page"
    assert client.post("/without-register-web").status_code in (404, 405)


def test_username_status(client):
    client.fake.reply["status"] = (200, {"exists": True, "external": False})
    assert client.get("/api/auth/username?u=bob-123").json() == {
        "valid": True, "exists": True, "external": False}
    assert client.get("/api/auth/username?u=a").json()["valid"] is False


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
