"""Секреты области: хранение в <ws>/.ws_secrets, last4 в GET, env и маскировка в /execute."""
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

KEY = "sk-live-0123456789abcdef"


@pytest.fixture
def client(appmod, ws_root, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "WORKDIR", str(tmp_path / "exec"))
    return TestClient(appmod.app)


@pytest.fixture
def ws(ws_root):
    p = ws_root / "wsA"
    (p / "output").mkdir(parents=True)
    (p / "output" / "a.txt").write_text("hello")
    return p


def _put(client, name, value, wid="wsA"):
    return client.put(f"/workspace/{wid}/secrets", json={"name": name, "value": value})


def test_set_list_delete_and_last4(client, ws):
    r = _put(client, "OPENAI_KEY", KEY)
    assert r.status_code == 200, r.text
    assert r.json()["last4"] == "cdef"
    assert KEY not in r.text
    _put(client, "PIN", "1234")
    r = client.get("/workspace/wsA/secrets")
    assert r.status_code == 200
    assert r.json()["secrets"] == [{"name": "OPENAI_KEY", "last4": "cdef"}, {"name": "PIN", "last4": ""}]
    assert KEY not in r.text and "1234" not in r.text

    f = ws / ".ws_secrets"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert json.loads(f.read_text()) == {"OPENAI_KEY": KEY, "PIN": "1234"}

    assert client.delete("/workspace/wsA/secrets/PIN").json()["deleted"] is True
    assert client.delete("/workspace/wsA/secrets/OPENAI_KEY").json()["secrets"] == []
    assert not f.exists()
    assert client.delete("/workspace/wsA/secrets/NOPE").json()["deleted"] is False


def test_overwrite_keeps_single_entry(client, ws):
    _put(client, "TOKEN", "first-value-1111")
    r = _put(client, "TOKEN", "second-value-2222")
    assert r.json()["secrets"] == [{"name": "TOKEN", "last4": "2222"}]


@pytest.mark.parametrize("name", ["PATH", "HOME", "LD_PRELOAD", "PYTHONPATH", "XDG_CACHE_HOME",
                                  "SANDBOX_API_TOKEN", "DOCKER_HOST", "1ABC", "A-B", "", "A" * 65])
def test_bad_or_reserved_names_rejected(client, ws, name):
    assert _put(client, name, "value-1234").status_code in (400, 422)


def test_bad_values_rejected(client, ws, appmod):
    assert _put(client, "K", "").status_code == 400
    assert _put(client, "K", "a\x00b").status_code == 400
    assert _put(client, "K", "x" * (appmod.SECRET_VALUE_MAX + 1)).status_code == 422


def test_bad_workspace(client, ws):
    assert client.get("/workspace/nope/secrets").status_code == 404
    assert client.get("/workspace/..%2F..%2Fetc/secrets").status_code in (400, 404)
    assert client.get("/workspace/a.b/secrets").status_code == 400


def test_max_secrets(client, ws, appmod, monkeypatch):
    monkeypatch.setattr(appmod, "SECRETS_MAX", 2)
    assert _put(client, "A", "1").status_code == 200
    assert _put(client, "B", "2").status_code == 200
    assert _put(client, "C", "3").status_code == 409
    assert _put(client, "A", "11").status_code == 200  # замена существующего не упирается в лимит


def test_hidden_from_files_download_and_editor(client, ws):
    _put(client, "OPENAI_KEY", KEY)
    r = client.get("/workspace/wsA/files")
    names = [f["filename"] for f in r.json()["files"]]
    assert ".ws_secrets" not in names and "output/a.txt" in names
    assert r.json()["secret_names"] == ["OPENAI_KEY"]
    assert KEY not in r.text

    assert client.get("/workspace/wsA/file/.ws_secrets").status_code == 404
    os.symlink("../.ws_secrets", ws / "output" / "link.txt")
    r = client.get("/workspace/wsA/file/output/link.txt")
    assert r.status_code == 404 and KEY not in r.text
    for path in (".ws_secrets", "output/link.txt"):
        for ep in ("editor/read", "raw", "read"):
            r = client.get(f"/workspace/wsA/{ep}", params={"path": path})
            assert r.status_code >= 400 or KEY not in r.text, (ep, path, r.status_code)
            assert KEY not in r.text, (ep, path)
    r = client.post("/workspace/wsA/edit", json={"path": ".ws_secrets", "old_str": "sk", "new_str": "x"})
    assert KEY not in r.text
    assert json.loads((ws / ".ws_secrets").read_text()) == {"OPENAI_KEY": KEY}
    r = client.put("/workspace/wsA/editor/write", json={"path": ".ws_secrets", "content": "{}"})
    assert r.status_code >= 400
    assert json.loads((ws / ".ws_secrets").read_text()) == {"OPENAI_KEY": KEY}
    r = client.post("/workspace/wsA/upload", files={"files": (".ws_secrets", b'{"X":"evil-1234"}')})
    assert json.loads((ws / ".ws_secrets").read_text()) == {"OPENAI_KEY": KEY}
    assert ".ws_secrets" not in client.get("/workspace/wsA/editor/tree").text


def test_safe_join_blocks_secrets(appmod, ws):
    with pytest.raises(ValueError):
        appmod._safe_join(str(ws), ".ws_secrets")
    with pytest.raises(ValueError):
        appmod._safe_join(str(ws), ".ws_secrets.abc.tmp")
    assert appmod._safe_join(str(ws), "output/.ws_secrets_notes.txt")


def test_load_ignores_symlink_and_hardlink(appmod, ws, tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"LEAK": "x" * 10}))
    os.symlink(other, ws / ".ws_secrets")
    assert appmod._load_secrets(str(ws)) == {}
    os.unlink(ws / ".ws_secrets")
    os.link(other, ws / ".ws_secrets")
    assert appmod._load_secrets(str(ws)) == {}


def test_load_drops_invalid_entries(appmod, ws):
    (ws / ".ws_secrets").write_text(json.dumps({"OK": "v", "PATH": "/evil", "bad-name": "v", "N": 5}))
    assert appmod._load_secrets(str(ws)) == {"OK": "v"}


def test_shell_gets_env_and_output_masked(client, ws):
    _put(client, "OPENAI_KEY", KEY)
    r = client.post("/execute", json={
        "is_shell": True, "workspace_id": "wsA",
        "commands": 'echo "val=$OPENAI_KEY"; printf %s "$OPENAI_KEY" | wc -c; echo "$OPENAI_KEY" >&2'})
    body = r.json()
    assert body["ok"] is True, body
    assert KEY not in body["stdout"] and KEY not in body["stderr"]
    assert "val=[secret OPENAI_KEY]" in body["stdout"]
    assert str(len(KEY)) in body["stdout"]
    assert "[secret OPENAI_KEY]" in body["stderr"]


def test_python_gets_env_and_output_masked(client, ws):
    _put(client, "OPENAI_KEY", KEY)
    r = client.post("/execute", json={
        "workspace_id": "wsA",
        "code": "import os; v=os.environ['OPENAI_KEY']; print('len', len(v)); print(v)"})
    body = r.json()
    assert body["ok"] is True, body
    assert f"len {len(KEY)}" in body["stdout"]
    assert KEY not in body["stdout"] and "[secret OPENAI_KEY]" in body["stdout"]


def test_no_secrets_without_workspace(appmod):
    assert appmod._load_secrets(None) == {}


def test_redact_prefers_longer_values(appmod):
    out = appmod._redact_secrets("A=abcdef B=abcdefgh", {"A": "abcdef", "B": "abcdefgh"})
    assert out == "A=[secret A] B=[secret B]"
    assert appmod._redact_secrets("x=abc", {"S": "abc"}) == "x=abc"  # короткие не маскируем
