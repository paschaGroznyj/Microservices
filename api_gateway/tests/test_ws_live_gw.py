"""gw_shared/ws_live_gw: области чата берутся из реестра юзера, живость — из песочницы."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gw_shared import ws_live_gw  # noqa: E402

REG = {"workspaces": [{"workspace_id": "wA", "title": "parser fix"}, {"workspace_id": "wB", "title": None},
                      {"workspace_id": "wC", "title": "pinned"}, {"workspace_id": "wD", "title": "gone"}]}
LIVE = {"items": [
    {"workspace_id": "wA", "exists": True, "immortal": False, "remaining_seconds": 9000, "ttl_seconds": 86400,
     "file_count": 3, "total_size_bytes": 12},
    {"workspace_id": "wB", "exists": True, "immortal": False, "remaining_seconds": 100, "ttl_seconds": 86400,
     "file_count": 1, "total_size_bytes": 1},
    {"workspace_id": "wC", "exists": True, "immortal": True, "remaining_seconds": None, "ttl_seconds": 86400,
     "file_count": 9, "total_size_bytes": 99},
    {"workspace_id": "wD", "exists": False},
]}


@pytest.fixture
def env():
    up = MagicMock()
    up.get = AsyncMock(return_value=httpx.Response(200, json=REG))

    async def req(method, url, **kw):
        if url.endswith("/workspaces/live"):
            return httpx.Response(200, json=LIVE)
        wid = url.split("/workspace/")[1].split("/")[0]
        return httpx.Response(200, json={"workspace_id": wid, "exists": True, "immortal": url.endswith("/touch") and False,
                                         "remaining_seconds": 86400, "ttl_seconds": 86400, "file_count": 1,
                                         "total_size_bytes": 1})
    up.request = AsyncMock(side_effect=req)
    user = {"v": {"user_id": 7}}
    ws_live_gw.bind(get_client=lambda: up, chats_url="http://chats/", sandbox_url="http://sb/",
                    get_user=AsyncMock(side_effect=lambda r: user["v"]))
    app = FastAPI(); app.include_router(ws_live_gw.router)
    return TestClient(app), up, user


def test_live_sorted_and_filtered(env):
    c, up, _ = env
    r = c.get("/api/chats/chat-1/workspaces/live")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    items = r.json()["items"]
    assert [i["workspace_id"] for i in items] == ["wB", "wA", "wC"]       # ближайшие первыми, закреплённые в конце
    assert items[0]["title"] == "wB" and items[1]["title"] == "parser fix"
    assert items[1]["editor_url"] == "/editor?chat_id=chat-1&workspace_id=wA"
    assert up.get.await_args.kwargs["params"] == {"user_id": 7, "chat_id": "chat-1"}
    m, url = up.request.await_args.args
    assert (m, url) == ("POST", "http://sb/workspaces/live")
    assert up.request.await_args.kwargs["json"] == {"ids": ["wA", "wB", "wC", "wD"]}


def test_live_empty_registry_skips_sandbox(env):
    c, up, _ = env
    up.get.return_value = httpx.Response(200, json={"workspaces": []})
    assert c.get("/api/chats/chat-1/workspaces/live").json()["items"] == []
    up.request.assert_not_called()


def test_unauthenticated(env):
    c, up, user = env
    user["v"] = None
    assert c.get("/api/chats/x/workspaces/live").status_code == 401
    assert c.post("/api/chats/x/workspaces/wA/extend").status_code == 401
    up.get.assert_not_called()


def test_extend_calls_touch(env):
    c, up, _ = env
    r = c.post("/api/chats/chat-1/workspaces/wA/extend")
    assert r.status_code == 200 and r.json()["item"]["remaining_seconds"] == 86400
    assert [a.args for a in up.request.await_args_list] == [("POST", "http://sb/workspace/wA/touch")]


def test_keep_then_touch(env):
    c, up, _ = env
    assert c.post("/api/chats/chat-1/workspaces/wA/keep").status_code == 200
    assert [a.args for a in up.request.await_args_list] == [
        ("POST", "http://sb/workspace/wA/keep"), ("POST", "http://sb/workspace/wA/touch")]


def test_unkeep_restarts_timer(env):
    c, up, _ = env
    assert c.delete("/api/chats/chat-1/workspaces/wC/keep").status_code == 200
    assert [a.args for a in up.request.await_args_list] == [
        ("DELETE", "http://sb/workspace/wC/keep"), ("POST", "http://sb/workspace/wC/touch")]


def test_foreign_workspace_forbidden(env):
    c, up, _ = env
    for call in (lambda: c.post("/api/chats/chat-1/workspaces/wZ/extend"),
                 lambda: c.post("/api/chats/chat-1/workspaces/wZ/keep"),
                 lambda: c.delete("/api/chats/chat-1/workspaces/wZ/keep")):
        assert call().status_code == 403
    up.request.assert_not_called()


def test_bad_ids(env):
    c, up, _ = env
    assert c.post("/api/chats/chat-1/workspaces/a%20b/extend").status_code == 400
    up.request.assert_not_called()


def test_sandbox_404_on_extend(env):
    c, up, _ = env
    up.request.side_effect = None
    up.request.return_value = httpx.Response(404, json={"detail": "nf"})
    assert c.post("/api/chats/chat-1/workspaces/wA/extend").status_code == 404


def test_delete_removes_workspace(env):
    c, up, _ = env
    r = c.delete("/api/chats/chat-1/workspaces/wA")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"deleted": "wA", "chat_id": "chat-1"}
    assert [a.args for a in up.request.await_args_list] == [("DELETE", "http://sb/workspace/wA")]


def test_delete_foreign_forbidden(env):
    c, up, _ = env
    assert c.delete("/api/chats/chat-1/workspaces/wZ").status_code == 403
    up.request.assert_not_called()


def test_delete_other_chat_forbidden(env):
    """Область из другого чата того же юзера удалить нельзя: реестр фильтрует по chat_id."""
    c, up, _ = env
    up.get = AsyncMock(return_value=httpx.Response(200, json={"workspaces": []}))
    assert c.delete("/api/chats/chat-2/workspaces/wA").status_code == 403
    up.request.assert_not_called()


def test_delete_sandbox_404(env):
    c, up, _ = env
    up.request.side_effect = None
    up.request.return_value = httpx.Response(404, json={"detail": "nf"})
    assert c.delete("/api/chats/chat-1/workspaces/wA").status_code == 404


def test_delete_sandbox_500_is_502(env):
    c, up, _ = env
    up.request.side_effect = None
    up.request.return_value = httpx.Response(500, json={"detail": "boom"})
    assert c.delete("/api/chats/chat-1/workspaces/wA").status_code == 502


def test_public_usage_filter():
    from gw_shared.ws_live_gw import _item
    live = {"workspace_id": "w", "usage": {"used_bytes": 850, "limit_bytes": 1024, "files_bytes": 800, "docker_bytes": 50, "warning_ratio": .8, "approximate": True, "docker_items": ["private"], "path": "/secret"}}
    u = _item({}, live, "chat")["usage"]
    assert u["used_bytes"] == 850 and u["limit_bytes"] == 1024
    assert "docker_items" not in u and "path" not in u
    live["usage"] = {"used_bytes": None, "limit_bytes": 1024}
    assert _item({}, live, "chat")["usage"]["used_bytes"] is None
    live.pop("usage")
    assert _item({}, live, "chat")["usage"] is None
