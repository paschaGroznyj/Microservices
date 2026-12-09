"""Тесты HTTP-эндпоинтов аутентификации через TestClient.
БД замокана (fake_db), сеть/Postgres не дёргаем.
"""
import pytest


# ---------- /register ----------

def test_register_success(client, fake_db):
    fake_db.add_user.return_value = 123
    r = client.post("/register", data={"username": "newuser", "password": "secret6"})
    assert r.status_code == 200
    assert r.json()["user_id"] == 123
    fake_db.add_user.assert_awaited_once()


def test_register_existing_user_returns_409(client, fake_db):
    fake_db.add_user.return_value = None
    r = client.post("/register", data={"username": "dup", "password": "secret6"})
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "user_exists" and body["field"] == "username"
    assert "войдите" in body["detail"]


def test_register_invalid_credentials_returns_400(client, fake_db):
    r = client.post("/register", data={"username": "ab", "password": "secret6"})
    assert r.status_code == 400
    assert r.json()["field"] == "username"
    fake_db.add_user.assert_not_awaited()


def test_register_short_password_points_to_password(client, fake_db):
    r = client.post("/register", data={"username": "ivanov-123", "password": "123"})
    assert r.status_code == 400
    assert r.json()["code"] == "password_short" and r.json()["field"] == "password"


# ---------- /login ----------

def test_login_success_sets_cookie(client, fake_db):
    fake_db.check_user_password.return_value = {"id": 56}
    r = client.post("/login", data={"username": "pavel", "password": "secret6"})
    assert r.status_code == 200
    assert r.json()["token_type"] == "bearer"
    assert "users_access_token" in r.cookies


def test_login_wrong_password_returns_401(client, fake_db):
    fake_db.check_user_password.return_value = None
    r = client.post("/login", data={"username": "pavel", "password": "wrongpass"})
    assert r.status_code == 401


@pytest.mark.parametrize("kind,code,field", [
    (None, "user_not_found", "username"),
    ("external", "external_account", "username"),
    ("password", "wrong_password", "password"),
])
def test_login_failure_reasons(client, fake_db, kind, code, field):
    fake_db.get_login_kind.return_value = kind
    fake_db.check_user_password.return_value = None
    r = client.post("/login", data={"username": "pavel", "password": "wrongpass"})
    assert r.status_code == 401
    body = r.json()
    assert (body["code"], body["field"]) == (code, field)
    assert isinstance(body["detail"], str) and body["detail"]
    if kind != "password":
        fake_db.check_user_password.assert_not_awaited()


def test_guest_login_removed(client):
    assert client.post("/guest-login").status_code in (404, 405)


@pytest.mark.parametrize("kind,exists,external", [
    (None, False, False), ("password", True, False), ("external", True, True),
])
def test_username_status(client, fake_db, kind, exists, external):
    fake_db.get_login_kind.return_value = kind
    r = client.post("/username/status", json={"username": "ivanov-123"})
    assert r.json() == {"exists": exists, "external": external}


def test_username_status_skips_db_for_bad_length(client, fake_db):
    r = client.post("/username/status", json={"username": "ab"})
    assert r.json() == {"exists": False, "external": False}
    fake_db.get_login_kind.assert_not_awaited()


# ---------- /logout ----------

def test_logout_clears_cookie(client):
    r = client.post("/logout")
    assert r.status_code == 200
    assert "вышел" in r.json()["message"]


# ---------- /register-and-login ----------

def test_register_and_login_success(client, fake_db):
    fake_db.add_user.return_value = 42
    r = client.post("/register-and-login", data={"username": "combo", "password": "secret6"})
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == 42 and body["token_type"] == "bearer"


def test_register_and_login_duplicate_returns_409(client, fake_db):
    fake_db.add_user.return_value = None
    r = client.post("/register-and-login", data={"username": "combo", "password": "secret6"})
    assert r.status_code == 409
