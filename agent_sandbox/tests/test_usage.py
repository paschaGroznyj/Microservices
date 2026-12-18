import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import threading
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(appmod, ws_root, monkeypatch):
    monkeypatch.setattr(appmod, "SANDBOX_API_TOKEN", "")
    return TestClient(appmod.app)


@pytest.fixture
def workspace(ws_root):
    ws = ws_root / "ws1"
    ws.mkdir()
    return ws


def test_usage_public_schema_and_worker_thread(client, appmod, workspace, monkeypatch):
    event_thread = []
    calls = []

    @appmod.app.middleware("http")
    async def record_thread(request, call_next):
        event_thread.append(threading.get_ident())
        return await call_next(request)

    def usage(path, wait=False):
        calls.append((path, wait, threading.get_ident()))
        return {"files": 100, "docker": 20, "total": 120,
                "docker_items": [{"name": "private-image", "bytes": 20}],
                "path": "/private/workspace", "secret": "do-not-expose"}

    monkeypatch.setattr(appmod.ws_quota, "ws_usage", usage)
    monkeypatch.setattr(appmod.ws_quota, "WS_QUOTA_BYTES", 1024 ** 3)
    monkeypatch.setattr(appmod.ws_quota, "WS_WARN_RATIO", 0.8)
    r = client.get("/workspace/ws1/usage")
    assert r.status_code == 200
    assert r.json() == {
        "workspace_id": "ws1", "used_bytes": 120, "limit_bytes": 1073741824,
        "files_bytes": 100, "docker_bytes": 20, "warning_ratio": 0.8,
        "approximate": True,
    }
    assert r.headers["cache-control"] == "no-store"
    assert calls[0][:2] == (str(workspace), True)
    assert calls[0][2] != event_thread[0]


def test_usage_unknown_files(client, appmod, workspace, monkeypatch):
    monkeypatch.setattr(appmod.ws_quota, "ws_usage",
                        lambda path, wait=False: {"files": None, "total": None, "docker": 42})
    r = client.get("/workspace/ws1/usage")
    assert r.status_code == 200
    assert r.json()["used_bytes"] is None
    assert r.json()["files_bytes"] is None
    assert r.json()["docker_bytes"] == 42


@pytest.mark.parametrize("wid, status", [("missing", 404), ("bad!", 400), ("x" * 65, 400),
                                        ("%2E%2E", 400), ("ws1%0A", 400)])
def test_usage_invalid_or_missing(client, appmod, monkeypatch, wid, status):
    usage = Mock()
    monkeypatch.setattr(appmod.ws_quota, "ws_usage", usage)
    assert client.get(f"/workspace/{wid}/usage").status_code == status
    usage.assert_not_called()


def test_usage_requires_sandbox_token(client, appmod, workspace, monkeypatch):
    monkeypatch.setattr(appmod, "SANDBOX_API_TOKEN", "token")
    assert client.get("/workspace/ws1/usage").status_code == 401
    assert client.get("/workspace/ws1/usage", headers={"X-Sandbox-Token": "bad"}).status_code == 401
    monkeypatch.setattr(appmod.ws_quota, "ws_usage", lambda *a, **kw: {})
    assert client.get("/workspace/ws1/usage", headers={"X-Sandbox-Token": "token"}).status_code == 200


def test_usage_counts_shadow_and_docker_with_ttl(client, appmod, workspace, monkeypatch):
    q = appmod.ws_quota
    monkeypatch.setattr(q, "_usage_cache", {})
    monkeypatch.setattr(q, "_usage_running", set())
    monkeypatch.setattr(q, "USAGE_TTL", 300)
    shadow = workspace / ".ws_meta" / "shadow"
    shadow.mkdir(parents=True)
    (shadow / "snapshot").write_bytes(b"s" * 65536)
    (workspace / "visible.txt").write_bytes(b"v" * 4096)
    real_size = q.dir_size
    size = Mock(side_effect=real_size)
    docker = Mock(return_value=(12345, [{"name": "internal", "bytes": 12345}]))
    monkeypatch.setattr(q, "dir_size", size)
    monkeypatch.setattr(q, "docker_usage", docker)
    first = client.get("/workspace/ws1/usage").json()
    assert first["files_bytes"] >= 65536 + 4096
    assert first["docker_bytes"] == 12345
    assert first["used_bytes"] == first["files_bytes"] + 12345
    assert client.get("/workspace/ws1/usage").json() == first
    assert size.call_count == docker.call_count == 1
    _, usage = q._usage_cache[str(workspace)]
    q._usage_cache[str(workspace)] = (0, usage)
    assert client.get("/workspace/ws1/usage").json() == first
    assert size.call_count == docker.call_count == 2


@pytest.mark.parametrize("cached", [{}, {"files": 10, "docker": 5, "total": 15}])
def test_files_usage_never_waits(client, appmod, workspace, monkeypatch, cached):
    (workspace / "file.txt").write_text("hello")
    usage = Mock(return_value=cached)
    monkeypatch.setattr(appmod.ws_quota, "ws_usage", usage)
    r = client.get("/workspace/ws1/files")
    assert r.status_code == 200
    usage.assert_called_once_with(str(workspace), wait=False)
    assert r.json()["files"] == [{"filename": "file.txt", "size_bytes": 5}]
    assert r.json()["total_size_bytes"] == 5
    assert r.json()["usage"]["used_bytes"] == cached.get("total")
    assert r.json()["usage"]["docker_bytes"] == cached.get("docker", 0)


def test_files_missing_stays_empty(client, appmod, monkeypatch):
    usage = Mock()
    monkeypatch.setattr(appmod.ws_quota, "ws_usage", usage)
    r = client.get("/workspace/missing/files")
    assert r.status_code == 200
    assert r.json()["files"] == []
    assert r.json()["usage"] is None
    usage.assert_not_called()


def test_files_returns_while_usage_refresh_is_blocked(client, appmod, workspace, monkeypatch):
    q = appmod.ws_quota
    monkeypatch.setattr(q, "_usage_cache", {})
    monkeypatch.setattr(q, "_usage_running", set())
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_size(path):
        started.set()
        release.wait(timeout=5)
        return 123

    def docker(path):
        finished.set()
        return 0, []

    monkeypatch.setattr(q, "dir_size", slow_size)
    monkeypatch.setattr(q, "docker_usage", docker)
    try:
        r = client.get("/workspace/ws1/files")
        assert r.status_code == 200
        assert started.wait(timeout=1)
        assert not finished.is_set()
        assert r.json()["usage"]["used_bytes"] is None
    finally:
        release.set()
        assert finished.wait(timeout=2)


@pytest.mark.parametrize("wid", ["bad!", "x" * 65, "%2E%2E", "ws1%0A"])
def test_files_rejects_bad_id_before_scanning(client, appmod, monkeypatch, wid):
    listing = Mock()
    monkeypatch.setattr(appmod, "_list_workspace_files", listing)
    assert client.get(f"/workspace/{wid}/files").status_code == 400
    listing.assert_not_called()
