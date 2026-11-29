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
