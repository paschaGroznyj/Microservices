"""Живые области на настоящем app.py: продление по кнопке и закрепление через .ws_hold."""
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def env(appmod, ws_root, monkeypatch):
    calls = []
    monkeypatch.setattr(appmod, "_notify_chats_workspace_ttl_sync", lambda *a: calls.append(("ttl",) + a) or True)
    monkeypatch.setattr(appmod, "_editor_notify", lambda *a: calls.append(("editor",) + a))
    return TestClient(appmod.app), appmod, ws_root, calls


def _live(c, wid):
    return c.post("/workspaces/live", json={"ids": [wid]}).json()["items"][0]


def test_extend_restarts_ttl(env):
    c, a, root, calls = env
    wid = a._create_workspace_dir()
    (root / wid / "out.txt").write_text("hello")
    (root / wid / ".last_active").write_text(str(time.time() - (a.WORKSPACE_TTL_SECONDS - 600)))
    it = _live(c, wid)
    assert it["remaining_seconds"] <= 600 and it["file_count"] == 1 and it["total_size_bytes"] == 5
    r = c.post(f"/workspace/{wid}/touch")
    assert r.status_code == 200
    assert r.json()["remaining_seconds"] >= a.WORKSPACE_TTL_SECONDS - 2
    assert _live(c, wid)["remaining_seconds"] >= a.WORKSPACE_TTL_SECONDS - 2
    assert ("ttl", wid, False, max(1, a.WORKSPACE_TTL_SECONDS // 3600), True) in calls


def test_keep_puts_ws_hold_and_survives_cleanup(env, monkeypatch):
    c, a, root, calls = env
    wid = a._create_workspace_dir()
    (root / wid / ".last_active").write_text(str(time.time() - 10 ** 6))
    assert c.post(f"/workspace/{wid}/keep").status_code == 200
    assert (root / wid / a.WORKSPACE_KEEP_MARKER).exists()
    assert a.WORKSPACE_KEEP_MARKER == ".ws_hold"
    it = _live(c, wid)
    assert it["immortal"] is True and it["remaining_seconds"] is None
    assert it["file_count"] == 0                     # .ws_hold — служебный, не файл пользователя
    # touch над закреплённой не трогает реестр как «временную»
    n = len(calls)
    assert c.post(f"/workspace/{wid}/touch").json()["immortal"] is True
    assert calls[n:] == []
    monkeypatch.setattr(a, "WORKSPACE_TTL_SECONDS", 1)
    a._cleanup_expired_workspaces()
    assert (root / wid).exists()


def test_unkeep_then_touch_gives_full_ttl(env):
    """Откреп в UI = DELETE keep + touch: старая область не удаляется при ближайшей очистке."""
    c, a, root, _ = env
    wid = a._create_workspace_dir()
    (root / wid / ".last_active").write_text(str(time.time() - 10 ** 6))
    c.post(f"/workspace/{wid}/keep")
    assert c.delete(f"/workspace/{wid}/keep").json()["status"] == "released"
    assert not (root / wid / ".ws_hold").exists()
    assert _live(c, wid)["remaining_seconds"] == 0       # без touch сгорела бы
    c.post(f"/workspace/{wid}/touch")
    assert _live(c, wid)["remaining_seconds"] >= a.WORKSPACE_TTL_SECONDS - 2
    assert a._cleanup_expired_workspaces() == 0
