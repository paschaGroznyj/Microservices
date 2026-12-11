"""gw_shared/avatars_gw.py: user_id только из сессии, проверка входа и прокси в chats_service."""
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gw_shared import avatars_gw as gw


class R:
    def __init__(self, code=200, content=b"{}", ctype="application/json"):
        self.status_code, self.content, self.headers = code, content, {"content-type": ctype}

    def json(self):
        import json
        return json.loads(self.content)


class FakeClient:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def request(self, method, url, timeout=None, **kw):
        self.calls.append((method, url, kw))
        v = self.routes.get((method, url.replace("http://chats", "")))
        if isinstance(v, Exception):
            raise v
        return v or R(404)


def make(routes, user={"username": "pavel", "user_id": 56}):
    fc = FakeClient(routes)

    async def get_user(_):
        return user
    gw.bind(get_client=lambda: fc, chats_url="http://chats/", get_user=get_user)
    app = FastAPI(); app.include_router(gw.router)
    return TestClient(app), fc


def test_requires_auth():
    c, fc = make({}, user=None)
    assert c.post("/api/profile/avatar", content=b"x", headers={"Content-Type": "image/png"}).status_code == 401
    assert c.delete("/api/profile/avatar").status_code == 401
    assert c.get("/api/avatars?ids=1").status_code == 401
    assert c.get("/api/avatars/1/0123456789.webp").status_code == 401
    assert fc.calls == []


def test_upload_uses_session_user_id():
    c, fc = make({("POST", "/avatars/56"): R(200, b'{"url":"/api/avatars/56/0123456789.webp"}')})
    r = c.post("/api/profile/avatar?user_id=1", content=b"\x89PNG", headers={"Content-Type": "image/png"})
    assert r.status_code == 200 and r.json()["url"].startswith("/api/avatars/56/")
    m, url, kw = fc.calls[0]
    assert (m, url, kw["content"], kw["headers"]) == ("POST", "http://chats/avatars/56", b"\x89PNG", {"Content-Type": "image/png"})


def test_upload_validation_and_errors(monkeypatch):
    c, fc = make({("POST", "/avatars/56"): R(400, '{"detail":"Нужно хотя бы 128×128 px"}'.encode())})
    assert c.post("/api/profile/avatar", content=b"x", headers={"Content-Type": "text/html"}).status_code == 415
    assert fc.calls == []
    r = c.post("/api/profile/avatar", content=b"x", headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 400 and "128" in r.json()["detail"]
    monkeypatch.setattr(gw, "MAX_BYTES", 3)
    assert c.post("/api/profile/avatar", content=b"12345", headers={"Content-Type": "image/jpeg"}).status_code == 413
    c, _ = make({("POST", "/avatars/56"): httpx.ConnectError("down")})
    assert c.post("/api/profile/avatar", content=b"x", headers={"Content-Type": "image/jpeg"}).status_code == 502


def test_delete_own():
    c, fc = make({("DELETE", "/avatars/56"): R(200, b'{"ok":true}')})
    assert c.delete("/api/profile/avatar").json() == {"ok": True}
    assert fc.calls[0][:2] == ("DELETE", "http://chats/avatars/56")


@pytest.mark.parametrize("ids", ["1,x", ",".join(["1"] * 101), "1;2"])
def test_list_validates(ids):
    c, fc = make({})
    assert c.get("/api/avatars", params={"ids": ids}).status_code == 422
    assert fc.calls == []


def test_list_and_image():
    c, fc = make({("GET", "/avatars"): R(200, b'{"avatars":{}}'),
                  ("GET", "/avatars/7/0123456789.webp"): R(200, b"RIFF", "image/webp")})
    assert c.get("/api/avatars").json() == {"avatars": {}} and fc.calls == []
    r = c.get("/api/avatars?ids=7,8")
    assert r.status_code == 200 and fc.calls[0][2]["params"] == {"ids": "7,8"}
    r = c.get("/api/avatars/7/0123456789.webp")
    assert r.status_code == 200 and r.content == b"RIFF" and "immutable" in r.headers["cache-control"]
    assert c.get("/api/avatars/7/NOTHEX.webp").status_code == 404
    assert c.get("/api/avatars/9/0123456789.webp").status_code == 404
