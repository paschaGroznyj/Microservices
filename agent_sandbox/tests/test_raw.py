"""GET /workspace/{id}/raw — превью/скачивание файла: MIME, Range 206, inline/attachment, защита путей."""
import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(appmod, ws_root):
    return TestClient(appmod.app)


def _ws(client):
    r = client.post("/workspace/create")
    return r.json()["workspace_id"], r.json()["path"]


def test_inline_mime_and_range(client):
    wid, path = _ws(client)
    os.makedirs(os.path.join(path, "out"))
    data = bytes(range(256)) * 40
    open(os.path.join(path, "out", "clip.mp4"), "wb").write(data)
    r = client.get(f"/workspace/{wid}/raw", params={"path": "out/clip.mp4"})
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers.get("accept-ranges") == "bytes"
    r = client.get(f"/workspace/{wid}/raw", params={"path": "out/clip.mp4"}, headers={"Range": "bytes=100-199"})
    assert r.status_code == 206 and r.content == data[100:200]
    assert r.headers["content-range"] == f"bytes 100-199/{len(data)}"


def test_download_attachment_and_types(client):
    wid, path = _ws(client)
    open(os.path.join(path, "a.webp"), "wb").write(b"RIFF0000WEBP")
    open(os.path.join(path, "p.html"), "w").write("<h1>x</h1>")
    r = client.get(f"/workspace/{wid}/raw", params={"path": "a.webp", "download": 1})
    assert r.headers["content-type"] == "image/webp" and r.headers["content-disposition"].startswith("attachment")
    r = client.get(f"/workspace/{wid}/raw", params={"path": "p.html"})
    assert r.headers["content-type"].startswith("text/html") and "utf-8" in r.headers["content-type"]


@pytest.mark.parametrize("p", ["../x", "/etc/passwd", ".ws_meta/state.json", ".ws_hold", "nope.txt"])
def test_bad_paths(client, p):
    wid, path = _ws(client)
    open(os.path.join(path, ".ws_hold"), "w").write("")
    r = client.get(f"/workspace/{wid}/raw", params={"path": p})
    assert r.status_code in (403, 404)


def test_no_name_fallback(client):
    """В отличие от /file/..., raw не ищет файл по имени в других папках."""
    wid, path = _ws(client)
    os.makedirs(os.path.join(path, "deep"))
    open(os.path.join(path, "deep", "f.png"), "wb").write(b"png")
    assert client.get(f"/workspace/{wid}/raw", params={"path": "f.png"}).status_code == 404


def test_secret_only_download(client):
    wid, path = _ws(client)
    open(os.path.join(path, ".env"), "w").write("T=1")
    assert client.get(f"/workspace/{wid}/raw", params={"path": ".env"}).status_code == 403
    r = client.get(f"/workspace/{wid}/raw", params={"path": ".env", "download": 1})
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment")


def test_unknown_ws_404(client):
    assert client.get("/workspace/nope/raw", params={"path": "a"}).status_code == 404


# ── версия файла после шага (теневой снимок), а не живой файл ────────

def _snap(client, wid, cid, phase):
    r = client.post(f"/workspace/{wid}/diff/snap",
                    json={"request_id": "rv", "chat_id": "c1", "call_id": cid, "phase": phase})
    assert r.status_code == 200


def test_step_version_not_live(client):
    """Скрин пересоздаётся под тем же именем: у каждого шага своя версия."""
    wid, path = _ws(client)
    os.makedirs(os.path.join(path, "out"))
    _snap(client, wid, "base", None)
    shots = [b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes([i]) * (2000 + i) for i in range(3)]
    for i, data in enumerate(shots):
        _snap(client, wid, f"t{i}", "pre")
        open(os.path.join(path, "out", "shot.png"), "wb").write(data)
        _snap(client, wid, f"t{i}", "post")
    etags = set()
    for i, data in enumerate(shots):
        r = client.get(f"/workspace/{wid}/raw",
                       params={"path": "out/shot.png", "request_id": "rv", "call_id": f"t{i}"})
        assert r.status_code == 200 and r.content == data
        assert r.headers["content-type"] == "image/png"
        assert r.headers["content-disposition"].startswith("inline")
        etags.add(r.headers["etag"])
        r2 = client.get(f"/workspace/{wid}/raw", headers={"If-None-Match": r.headers["etag"]},
                        params={"path": "out/shot.png", "request_id": "rv", "call_id": f"t{i}"})
        assert r2.status_code == 304
    assert len(etags) == 3
    # без версии — живой файл (последний)
    assert client.get(f"/workspace/{wid}/raw", params={"path": "out/shot.png"}).content == shots[-1]


def test_step_version_nested_repo_and_fallback(client):
    wid, path = _ws(client)
    repo = os.path.join(path, "repo")
    os.makedirs(repo)
    import subprocess
    subprocess.run(["git", "init", "-q", repo], check=True)
    _snap(client, wid, "base", None)
    _snap(client, wid, "t1", "pre")
    open(os.path.join(repo, "a.txt"), "w").write("v1\n")
    _snap(client, wid, "t1", "post")
    open(os.path.join(repo, "a.txt"), "w").write("v2\n")
    r = client.get(f"/workspace/{wid}/raw", params={"path": "repo/a.txt", "request_id": "rv", "call_id": "t1"})
    assert r.status_code == 200 and r.text == "v1\n" and r.headers["x-ws-version"] != "live"
    # неизвестный шаг: живой файл с пометкой
    r = client.get(f"/workspace/{wid}/raw", params={"path": "repo/a.txt", "request_id": "rv", "call_id": "nope"})
    assert r.status_code == 200 and r.text == "v2\n" and r.headers["x-ws-version"] == "live"
    # служебные пути закрыты и с версией
    r = client.get(f"/workspace/{wid}/raw",
                   params={"path": ".ws_meta/shadow/state.json", "request_id": "rv", "call_id": "t1"})
    assert r.status_code == 404
