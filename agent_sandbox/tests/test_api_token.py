from fastapi.testclient import TestClient


def test_token_disabled_by_default(appmod, monkeypatch):
    monkeypatch.setattr(appmod, "SANDBOX_API_TOKEN", "")
    c = TestClient(appmod.app)
    assert c.get("/workspace/abc/files").status_code != 401


def test_token_required(appmod, ws_root, monkeypatch):
    monkeypatch.setattr(appmod, "SANDBOX_API_TOKEN", "s3cret")
    c = TestClient(appmod.app)
    assert c.get("/health").status_code == 200
    assert c.get("/workspace/abc/files").status_code == 401
    assert c.get("/workspace/abc/files", headers={"X-Sandbox-Token": "bad"}).status_code == 401
    assert c.post("/execute", json={"code": "print(1)"}).status_code == 401
    assert c.get("/workspace/abc/files", headers={"X-Sandbox-Token": "s3cret"}).status_code != 401


def test_secrets_only_for_trusted(appmod, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    appmod._TRUSTED_RUN.set(False)
    assert "GITHUB_TOKEN" not in appmod._secret_env()
    appmod._TRUSTED_RUN.set(True)
    assert appmod._secret_env()["GITHUB_TOKEN"] == "ghp_test"
    appmod._TRUSTED_RUN.set(False)


def test_untrusted_run_has_no_token(appmod, monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    appmod._TRUSTED_RUN.set(False)
    r = appmod._run_code_sync("import os;print(os.environ.get('GITHUB_TOKEN','-'))", 30, str(tmp_path / "r"))
    assert r["stdout"].strip() == "-"
