"""ws_live: сводка областей (файлы, объём, таймер) и продление TTL."""
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ws_live  # noqa: E402

TTL = 24 * 3600


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    calls = {"notify": [], "editor": []}

    def touch(wid):
        (root / wid / ".last_active").write_text(str(time.time()))

    ws_live.bind(
        workspaces_dir=lambda: str(root), ttl_seconds=TTL, keep_marker=".ws_hold",
        service_names={".ws_meta", ".ws_hold", ".last_active", ".created_at", ".tasks", ".home", ".ws_secrets"},
        meta_dir=".ws_meta", touch_workspace=touch,
        notify_ttl=lambda *a: calls["notify"].append(a) or True,
        editor_notify=lambda *a: calls["editor"].append(a),
    )
    ws_live._size_cache.clear()
    app = FastAPI(); app.include_router(ws_live.router)
    return TestClient(app), root, calls


def mk(root, wid, age_h=0.0, files=None, hold=False):
    ws = root / wid
    (ws / "output").mkdir(parents=True)
    (ws / ".created_at").write_text(str(time.time() - age_h * 3600))
    (ws / ".ws_meta").mkdir()
    (ws / ".ws_meta" / "big").write_bytes(b"x" * 5000)
    (ws / ".home").mkdir()
    (ws / ".home" / "cache").write_bytes(b"x" * 7000)
    for name, size in (files or {}).items():
        p = ws / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"a" * size)
    if hold:
        (ws / ".ws_hold").write_text("1")
    return ws


def test_live_counts_user_files_only(env):
    c, root, _ = env
    mk(root, "w1", age_h=20, files={"a.txt": 100, "output/b.bin": 900, "repo/.ws_meta/x": 10})
    r = c.post("/workspaces/live", json={"ids": ["w1"]})
    it = r.json()["items"][0]
    assert it["exists"] and not it["immortal"]
    # служебные .ws_meta/.home/.created_at в корне не считаются; вложенная .ws_meta — тоже
    assert it["file_count"] == 2 and it["total_size_bytes"] == 1000
    assert 3.9 * 3600 < it["remaining_seconds"] <= 4 * 3600


def test_live_missing_bad_and_hold(env):
    c, root, _ = env
    mk(root, "keep", age_h=30, hold=True)
    r = c.post("/workspaces/live", json={"ids": ["keep", "gone", "../etc", "keep"]})
    items = r.json()["items"]
    assert [i["workspace_id"] for i in items] == ["keep", "gone"]
    assert items[0]["immortal"] and items[0]["remaining_seconds"] is None
    assert items[1] == {"workspace_id": "gone", "exists": False}


def test_live_limit_ids(env):
    c, _, _ = env
    assert c.post("/workspaces/live", json={"ids": [f"w{i}" for i in range(51)]}).status_code == 422


def test_touch_resets_ttl_and_syncs_registry(env):
    c, root, calls = env
    mk(root, "w2", age_h=23.5)
    before = c.post("/workspaces/live", json={"ids": ["w2"]}).json()["items"][0]["remaining_seconds"]
    assert before <= 1800
    r = c.post("/workspace/w2/touch")
    assert r.status_code == 200 and r.json()["remaining_seconds"] >= TTL - 2
    assert calls["notify"] == [("w2", False, 24, True)]
    assert calls["editor"] and calls["editor"][0][1] == "ttl"


def test_touch_404(env):
    c, _, calls = env
    assert c.post("/workspace/nope/touch").status_code == 404
    assert calls["notify"] == []


def test_size_cache_and_fresh(env):
    c, root, _ = env
    ws = mk(root, "w3", files={"a": 10})
    assert ws_live.info("w3")["total_size_bytes"] == 10
    (ws / "b").write_bytes(b"b" * 5)
    assert ws_live.info("w3")["total_size_bytes"] == 10          # кэш
    assert ws_live.info("w3", fresh=True)["total_size_bytes"] == 15


def test_live_public_quota(env, monkeypatch):
    c, root, _ = env
    mk(root, "quota")
    monkeypatch.setattr(ws_live.ws_quota, "ws_usage", lambda path, wait=False: {"total": 900, "files": 800, "docker": 100, "docker_items": ["private"]})
    item = c.post("/workspaces/live", json={"ids": ["quota", "gone"]}).json()["items"]
    assert item[0]["usage"]["used_bytes"] == 900
    assert item[0]["usage"]["limit_bytes"] == ws_live.ws_quota.WS_QUOTA_BYTES
    assert item[0]["usage"]["docker_bytes"] == 100
    assert "docker_items" not in item[0]["usage"]
    assert item[1] == {"workspace_id": "gone", "exists": False}


def test_live_unknown_quota(env, monkeypatch):
    c, root, _ = env
    mk(root, "unknown")
    monkeypatch.setattr(ws_live.ws_quota, "ws_usage", lambda path, wait=False: {"total": None, "files": None, "docker": 0})
    u = c.post("/workspaces/live", json={"ids": ["unknown"]}).json()["items"][0]["usage"]
    assert u["used_bytes"] is None and u["files_bytes"] is None
    assert u["limit_bytes"] > 0
