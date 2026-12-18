"""ws_quota: квота области, защита диска фабрики и учёт DinD."""
import json
import os
import subprocess
import sys
import time

import pytest

import ws_quota as q

GB = q.GiB


@pytest.fixture(autouse=True)
def _reset_cache():
    q._usage_cache.clear()
    q._usage_running.clear()
    yield
    q._usage_cache.clear()
    q._usage_running.clear()


def _disk(monkeypatch, free_gb, total_gb=200):
    monkeypatch.setattr(q, "disk_free", lambda p: (int(free_gb * GB), int(total_gb * GB)))


@pytest.mark.parametrize("cmd", [
    "du -sh . 2>/dev/null | sort -rh | head -20",
    "rm -rf dsh history.git && docker image prune -f",
    "cd out && rm -rf frames_* ; df -h /tmp",
    "docker rm -f dsh-mcp-screens && docker rmi deepseek-harness:local",
    "find . -name '*.png' -delete",
    "find . -name '*.tmp' -exec rm {} +",
    "docker system df",
    "git worktree remove --force ../x",
])
def test_cleanup_commands_allowed(cmd):
    assert q.is_cleanup(cmd)


@pytest.mark.parametrize("cmd", [
    "npm install", "rm x && npm i", "docker run -d img", "docker build .",
    "rm a > b", "echo $(curl x)", "find . -exec sh -c 'x' \\;", "", "rmfoo",
    "docker exec c npm install", "cat a | tee b",
])
def test_non_cleanup_blocked(cmd):
    assert not q.is_cleanup(cmd)


def test_precheck_blocks_on_low_disk_but_allows_cleanup(monkeypatch, tmp_path):
    _disk(monkeypatch, 3)
    v = q.precheck(str(tmp_path), "npm install")
    assert v.block and "Диск фабрики почти заполнен" in v.block
    assert q.precheck(str(tmp_path), None).block  # Python-код тоже
    v = q.precheck(str(tmp_path), "rm -rf big && df -h")
    assert v.block is None and v.warning  # уборка идёт, но с предупреждением


def test_precheck_warns_on_low_disk(monkeypatch, tmp_path):
    _disk(monkeypatch, 10)
    monkeypatch.setattr(q, "ws_usage", lambda p, wait=False: {"files": 1, "docker": 0, "total": 1})
    v = q.precheck(str(tmp_path), "ls")
    assert v.block is None and "свободно 10.0 ГБ" in v.warning


def test_precheck_quota(monkeypatch, tmp_path):
    _disk(monkeypatch, 100)
    monkeypatch.setattr(q, "WS_QUOTA_BYTES", 1000)
    monkeypatch.setattr(q, "WS_WARN_RATIO", 0.8)
    u = {"files": 700, "docker": 500, "total": 1200,
         "docker_items": [{"kind": "контейнер", "name": "dsh-mcp-screens", "bytes": 500}]}
    monkeypatch.setattr(q, "ws_usage", lambda p, wait=False: u)
    v = q.precheck(str(tmp_path), "npm install")
    assert v.block and "превысила квоту" in v.block and "dsh-mcp-screens" in v.block
    assert q.precheck(str(tmp_path), "docker rm -f dsh-mcp-screens").block is None
    u2 = dict(u, files=400, total=900)
    monkeypatch.setattr(q, "ws_usage", lambda p, wait=False: u2)
    v = q.precheck(str(tmp_path), "npm install")
    assert v.block is None and "из квоты" in v.warning


def test_precheck_unknown_usage_does_not_block(monkeypatch, tmp_path):
    _disk(monkeypatch, 100)
    monkeypatch.setattr(q, "ws_usage", lambda p, wait=False: {})
    v = q.precheck(str(tmp_path), "npm install")
    assert v.block is None and v.warning is None


def test_ws_usage_counts_files_and_owned_docker(monkeypatch, tmp_path):
    (tmp_path / "f.bin").write_bytes(b"x" * 300_000)
    os.makedirs(tmp_path / ".ws_meta")
    (tmp_path / ".ws_meta" / "docker_owned.json").write_text(json.dumps(
        {"containers": ["c1", "gone"], "images": ["i1"]}))

    def fake_get(path, timeout=None):
        if path.startswith("/containers/json"):
            return [{"Id": "c1", "Names": ["/dsh"], "SizeRw": 5 * GB},
                    {"Id": "c2", "Names": ["/other"], "SizeRw": 9 * GB}]
        return [{"Id": "i1", "RepoTags": ["dsh:local"], "Size": 2 * GB}]
    monkeypatch.setattr(q, "docker_get", fake_get)
    u = q.ws_usage(str(tmp_path), wait=True)
    assert u["files"] >= 300_000
    assert u["docker"] == 7 * GB
    assert {x["name"] for x in u["docker_items"]} == {"dsh", "dsh:local"}
    assert u["total"] == u["files"] + 7 * GB


def test_ws_usage_background_returns_stale(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(q, "_compute_usage", lambda p: calls.append(p) or {"total": 1})
    assert q.ws_usage(str(tmp_path)) == {}  # первый раз — в фоне, не блокирует
    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)
    assert calls == [str(tmp_path)]


def test_record_docker_window(monkeypatch, tmp_path):
    now = int(time.time())
    monkeypatch.setattr(q, "docker_get", lambda path, timeout=None: (
        [{"Id": "old", "Created": now - 3600}, {"Id": "new", "Created": now}, {"Id": "kept", "Created": 1}]
        if path.startswith("/containers") else [{"Id": "img", "Created": now}]))
    os.makedirs(tmp_path / ".ws_meta")
    (tmp_path / ".ws_meta" / "docker_owned.json").write_text(json.dumps(
        {"containers": ["kept", "removed"], "images": []}))
    owned = q.record_docker_window(str(tmp_path), now - 5, now + 1)
    assert owned == {"containers": ["kept", "new"], "images": ["img"]}
    assert q.load_owned(str(tmp_path)) == owned


def test_watch_kills_tokened_processes_and_stops_containers(monkeypatch, tmp_path):
    os.makedirs(tmp_path / ".ws_meta")
    (tmp_path / ".ws_meta" / "docker_owned.json").write_text(json.dumps({"containers": ["mine"], "images": []}))
    w = q.Watch(str(tmp_path), str(tmp_path), "docker exec mine npm i")
    env = {**os.environ, **w.env}
    # внук уходит в свою сессию (setsid) — по группе его не убить, по метке в env — да
    p = subprocess.Popen([sys.executable, "-c",
                          "import os,subprocess,sys,time;"
                          "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],start_new_session=True);"
                          "time.sleep(60)"], env=env)
    other = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
    try:
        for _ in range(100):
            if len(q.pids_with_token(w.token)) >= 2:
                break
            time.sleep(0.05)
        assert len(q.pids_with_token(w.token)) >= 2
        stopped = []
        monkeypatch.setattr(q, "docker_get", lambda path, timeout=None: [
            {"Id": "mine", "Names": ["/dsh-mcp-screens"], "Created": 1},
            {"Id": "fresh", "Names": ["/built-now"], "Created": int(time.time())},
            {"Id": "foreign", "Names": ["/catchpm-postgres"], "Created": 1}])
        monkeypatch.setattr(q, "docker_post", lambda path, timeout=30: stopped.append(path))
        _disk(monkeypatch, 1)
        assert w.check_once() is True
        p.wait(timeout=10)
        time.sleep(0.2)
        assert q.pids_with_token(w.token) == []
        assert other.poll() is None  # чужой процесс жив
        assert stopped == ["/containers/mine/stop?t=5", "/containers/fresh/stop?t=5"]
        assert "Запуск прерван" in w.note() and "dsh-mcp-screens" in w.note()
    finally:
        for pr in (p, other):
            if pr.poll() is None:
                pr.kill()


def test_watch_no_kill_when_space_ok(monkeypatch, tmp_path):
    _disk(monkeypatch, 50)
    w = q.Watch(str(tmp_path), str(tmp_path))
    assert w.check_once() is False and w.note() is None


# ── интеграция с app ────────────────────────────────────────────────

def test_app_run_blocked_on_low_disk(appmod, monkeypatch, tmp_path):
    _disk(monkeypatch, 1)
    res = appmod._run_commands_sync("npm install left-pad", 30, str(tmp_path / "run"))
    assert res["ok"] is False and "Диск фабрики почти заполнен" in res["error"]
    res = appmod._run_code_sync("print(1)", 30, str(tmp_path / "run2"))
    assert res["ok"] is False and "Диск фабрики" in res["error"]


def test_app_cleanup_passes_with_warning(appmod, monkeypatch, tmp_path):
    _disk(monkeypatch, 1)
    res = appmod._run_commands_sync("echo cleanup-ok", 30, str(tmp_path / "run"))
    assert res["ok"] is True and "cleanup-ok" in res["stdout"]
    assert "Место заканчивается" in res["warning"]


def test_app_run_gets_token_env(appmod, monkeypatch, tmp_path):
    _disk(monkeypatch, 100)
    res = appmod._run_commands_sync('printenv AUGENT_RUN_TOKEN', 30, str(tmp_path / "run"))
    assert res["ok"] is True and len(res["stdout"].strip()) == 32
    res = appmod._run_code_sync("import os; print(os.environ['AUGENT_RUN_TOKEN'])", 30, str(tmp_path / "r2"))
    assert res["ok"] is True and len(res["stdout"].strip()) == 32
    assert "warning" not in res


def test_app_watchdog_kills_long_run(appmod, monkeypatch, tmp_path):
    state = {"free": 100}
    monkeypatch.setattr(q, "disk_free", lambda p: (int(state["free"] * GB), 200 * GB))
    monkeypatch.setattr(q, "WATCH_INTERVAL", 0.2)
    monkeypatch.setattr(q, "docker_get", lambda *a, **k: [])
    import threading
    threading.Timer(1.0, lambda: state.update(free=1)).start()
    t = time.monotonic()
    res = appmod._run_commands_sync("sleep 30; echo never", 60, str(tmp_path / "run"))
    assert time.monotonic() - t < 15
    assert res["ok"] is False and "Запуск прерван" in res["error"]
    assert "never" not in (res.get("stdout") or "")


@pytest.mark.parametrize("setting, expected", [(None, GB), ("invalid", GB), ("2.5", int(2.5 * GB))])
def test_quota_default_and_override(setting, expected):
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1"}
    env.pop("WS_QUOTA_GB", None)
    if setting is not None:
        env["WS_QUOTA_GB"] = setting
    result = subprocess.run(
        [sys.executable, "-c", "import ws_quota; print(ws_quota.WS_QUOTA_BYTES)"],
        env=env, capture_output=True, text=True, check=True,
    )
    assert int(result.stdout) == expected


def test_deployment_quota_defaults_match():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    assert "WS_QUOTA_GB=1\n" in (root / "env.example").read_text()
    assert "WS_QUOTA_GB=${WS_QUOTA_GB:-1}" in (root / "docker-compose.yml").read_text()
