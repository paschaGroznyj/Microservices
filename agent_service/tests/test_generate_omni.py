"""
test_generate_omni.py — integration test with mocked httpx.

Network calls are replaced with httpx.MockTransport:
  POST /videos      -> task id
  GET  /videos/{id} -> status=succeeded
  GET  /videos/{id}/content -> bytes of a minimal mp4

Also covers _build_payload, _coerce_list and param coercion (unit-level).
"""
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import httpx
import asyncio
import pytest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.setdefault("FERNET_KEY", base64.urlsafe_b64encode(b"0" * 32).decode())

import agent.tools.content.tool_generate_omni as tog
from agent.core import media_jobs


# ---------------------------------------------------------------------------
# Shared in-memory Redis stub
# ---------------------------------------------------------------------------
class FakeRedis:
    def __init__(self):
        self.d = {}

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.d:
            return 0
        self.d[k] = v
        return 1

    async def get(self, k):
        return self.d.get(k)

    async def delete(self, k):
        self.d.pop(k, None)


@pytest.fixture(autouse=True)
def fresh_redis(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(media_jobs, "_redis", r)
    monkeypatch.setattr(media_jobs, "_redis_failed", False)
    yield r


# ---------------------------------------------------------------------------
# Minimal fake mp4 bytes (not a real mp4, just bytes for size check)
# ---------------------------------------------------------------------------
FAKE_MP4 = b"\x00" * 2048


# ---------------------------------------------------------------------------
# MockTransport helper
# ---------------------------------------------------------------------------
def make_transport(task_id="omni-task-1"):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/videos") and request.method == "POST":
            body = json.loads(request.content)
            assert body["model"] == tog.MODEL_ID
            return httpx.Response(200, json={"id": task_id, "status": "queued"})
        if f"/videos/{task_id}" in path and not path.endswith("/content"):
            return httpx.Response(200, json={"id": task_id, "status": "succeeded"})
        if path.endswith("/content"):
            return httpx.Response(200, content=FAKE_MP4,
                                  headers={"content-type": "video/mp4"})
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# Integration test
# ---------------------------------------------------------------------------
def test_generate_omni_video_text_to_video(monkeypatch, tmp_path):
    """Full flow: prompt -> POST -> poll -> download -> done report."""
    real_client = httpx.AsyncClient

    def patched_client(*a, **kw):
        return real_client(*a, transport=make_transport(), **kw)

    monkeypatch.setattr(tog.httpx, "AsyncClient", patched_client)
    monkeypatch.setattr(tog, "get_router_api_config",
                        lambda: {"api_key": "k", "base_url": "https://router.test/api/v1"})
    monkeypatch.setattr(tog, "resolve_router_api_key",
                        AsyncMock(side_effect=lambda a: ("k", None)))
    monkeypatch.setattr(tog, "OMNI_WAIT_SEC", 60)
    monkeypatch.setattr(tog, "POLL_INTERVAL_SEC", 0)
    monkeypatch.setattr(tog.os.path, "getsize", lambda p: 2048)

    # Fake OBS upload
    async def fake_upload(path, chat_id):
        return "catchpm/omni/test.mp4"
    monkeypatch.setattr(tog.obs_file_storage, "upload_user_file", fake_upload)

    # Redirect GENERATED_ROOT to tmp_path
    monkeypatch.setattr(tog, "GENERATED_ROOT", str(tmp_path))

    class FakeAgent:
        _pending_generated_files = []
        def _ctx_get(self, k, default=None): return "chat-123" if k == "chat_id" else default

    tool_fn = tog.make_generate_omni_video_tool(FakeAgent(), images=[])
    result = asyncio.run(tool_fn.coroutine(
        prompt="a cat in space",
        aspect_ratio="16:9",
        duration=5,
        resolution="720p",
    ))
    assert "done" in result.lower() or "task" in result.lower()


def test_generate_omni_video_dedup(monkeypatch):
    """Same payload fingerprint -> return existing job without new POST."""
    post_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            post_count["n"] += 1
            return httpx.Response(200, json={"id": "dedup-task", "status": "queued"})
        if "dedup-task" in request.url.path and not request.url.path.endswith("/content"):
            return httpx.Response(200, json={"id": "dedup-task", "status": "succeeded"})
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=FAKE_MP4, headers={"content-type": "video/mp4"})
        return httpx.Response(404)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def patched_client(*a, **kw):
        return real_client(*a, transport=transport, **kw)

    monkeypatch.setattr(tog.httpx, "AsyncClient", patched_client)
    monkeypatch.setattr(tog, "get_router_api_config",
                        lambda: {"api_key": "k", "base_url": "https://router.test/api/v1"})
    monkeypatch.setattr(tog, "resolve_router_api_key",
                        AsyncMock(side_effect=lambda a: ("k", None)))
    monkeypatch.setattr(tog, "OMNI_WAIT_SEC", 60)
    monkeypatch.setattr(tog, "POLL_INTERVAL_SEC", 0)

    async def fake_upload(path, chat_id):
        return "catchpm/omni/test.mp4"
    monkeypatch.setattr(tog.obs_file_storage, "upload_user_file", fake_upload)
    monkeypatch.setattr(tog.os.path, "getsize", lambda p: 2048)

    class FakeAgent:
        _pending_generated_files = []
        def _ctx_get(self, k, default=None): return "chat-dedup" if k == "chat_id" else default

    import tempfile, os as _os
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr(tog, "GENERATED_ROOT", tmp)

    tool_fn = tog.make_generate_omni_video_tool(FakeAgent(), images=[])
    asyncio.run(tool_fn.coroutine(prompt="dedup test", duration=5))
    asyncio.run(tool_fn.coroutine(prompt="dedup test", duration=5))
    # Second call must not POST again
    assert post_count["n"] == 1


# ---------------------------------------------------------------------------
# Unit tests: _coerce_list
# ---------------------------------------------------------------------------
def test_coerce_list_none():
    assert tog._coerce_list(None) == []

def test_coerce_list_empty():
    assert tog._coerce_list("") == []

def test_coerce_list_csv():
    assert tog._coerce_list("a,b") == ["a", "b"]

def test_coerce_list_json():
    assert tog._coerce_list('["x","y"]') == ["x", "y"]

def test_coerce_list_python_list():
    assert tog._coerce_list(["a", "b"]) == ["a", "b"]


# ---------------------------------------------------------------------------
# Unit tests: _build_payload
# ---------------------------------------------------------------------------
def _p(**kw):
    defaults = dict(prompt="t", aspect_ratio="16:9", duration=5, resolution="720p",
                    size=None, generate_audio=True, seed=None,
                    first_frame_uri=None, last_frame_uri=None,
                    ref_uris=[], previous_job_id=None)
    defaults.update(kw)
    return tog._build_payload(**defaults)


def test_payload_model(): assert _p()["model"] == tog.MODEL_ID
def test_payload_no_frames(): assert "frame_images" not in _p()
def test_payload_first_frame():
    p = _p(first_frame_uri="http://a.jpg")
    assert p["frame_images"][0]["frame_type"] == "first_frame"
def test_payload_both_frames():
    p = _p(first_frame_uri="http://a.jpg", last_frame_uri="http://b.jpg")
    assert {f["frame_type"] for f in p["frame_images"]} == {"first_frame", "last_frame"}
def test_payload_image_ref():
    assert _p(ref_uris=["http://ref.jpg"])["input_references"][0]["type"] == "image_url"
def test_payload_video_ref_ext():
    assert _p(ref_uris=["http://clip.mp4"])["input_references"][0]["type"] == "video_url"
def test_payload_video_ref_data():
    assert _p(ref_uris=["data:video/mp4;base64,ZZ"])["input_references"][0]["type"] == "video_url"
def test_payload_seed(): assert _p(seed=7)["seed"] == 7
def test_payload_no_seed(): assert "seed" not in _p()
def test_payload_prev_job(): assert _p(previous_job_id="x")["previous_job_id"] == "x"
def test_payload_no_prev_job(): assert "previous_job_id" not in _p()
def test_payload_valid_size(): assert _p(size="1920x1080")["size"] == "1920x1080"
def test_payload_invalid_size(): assert "size" not in _p(size="bad")
def test_payload_audio_false(): assert _p(generate_audio=False)["generate_audio"] is False


# ---------------------------------------------------------------------------
# Unit tests: param coercion
# ---------------------------------------------------------------------------
def test_aspect_coerce():
    ar = "4:3"
    if ar not in tog.ALLOWED_ASPECT: ar = tog.DEFAULT_ASPECT
    assert ar == "16:9"

def test_dur_min(): assert max(tog.MIN_DUR, min(tog.MAX_DUR, 1)) == tog.MIN_DUR
def test_dur_max(): assert max(tog.MIN_DUR, min(tog.MAX_DUR, 100)) == tog.MAX_DUR
def test_res_coerce():
    r = "480p"
    if r not in tog.ALLOWED_RES: r = tog.DEFAULT_RES
    assert r == "720p"

def test_model_id(): assert tog.MODEL_ID == "google/gemini-omni-1.2-flash"
def test_allowed_res_4k(): assert "4K" in tog.ALLOWED_RES
def test_dur_range():
    assert tog.MIN_DUR == 3
    assert tog.MAX_DUR == 15


# ---------------------------------------------------------------------------
# Reference sources: media_id (Redis/attachments), local paths, frames
# ---------------------------------------------------------------------------

class _Att:
    def __init__(self, name, mime, raw):
        self.name, self.mime, self.raw = name, mime, raw

    def read(self):
        return self.raw


def _patch_attachments(monkeypatch, by_mid=None, by_ref=None):
    from agent.media import attachments as att_mod

    async def fake_mid(chat_id, mid):
        a = (by_mid or {}).get(mid)
        return (a, None) if a else (None, "not in chat")

    async def fake_ref(chat_id, ref):
        a = (by_ref or {}).get(ref)
        return (a, None) if a else (None, "not in chat")

    monkeypatch.setattr(att_mod, "resolve_media_id", fake_mid)
    monkeypatch.setattr(att_mod, "resolve", fake_ref)


def test_media_kind():
    assert tog._media_kind("data:video/mp4;base64,AA") == "video"
    assert tog._media_kind("data:image/png;base64,AA") == "image"
    assert tog._media_kind("https://x.test/a.MP4?sig=1") == "video"
    assert tog._media_kind("https://x.test/a.png") == "image"


def test_media_id_screenshot_and_video(monkeypatch):
    _patch_attachments(monkeypatch, by_mid={
        "b44f92eede70": _Att("pasted.png", "image/png", b"\x89PNG"),
        "aaaabbbbcccc": _Att("clip.mp4", "video/mp4", b"\x00\x00mp4"),
        "ddddeeeeffff": _Att("clip.webm", "", b"webm"),  # MIME only from name
    })
    uris, warns = asyncio.run(tog._resolve_refs(
        None, [], "chat", urls=[], image_keys=[], user_indexes=[],
        media_ids=["b44f92eede70", "aaaabbbbcccc", "ddddeeeeffff", "000000000000"]))
    assert uris[0].startswith("data:image/png;base64,")
    assert uris[1].startswith("data:video/mp4;base64,")
    assert uris[2].startswith("data:video/webm;base64,")
    assert len(warns) == 1 and "000000000000" in warns[0]
    refs = tog._build_payload(
        prompt="p", aspect_ratio="16:9", duration=5, resolution="720p", size=None,
        generate_audio=True, seed=None, first_frame_uri=None, last_frame_uri=None,
        ref_uris=uris, previous_job_id=None)["input_references"]
    assert [r["type"] for r in refs] == ["image_url", "video_url", "video_url"]


def test_media_id_rejects_non_media_and_big(monkeypatch):
    monkeypatch.setattr(tog, "MAX_REF_BYTES", 10)
    _patch_attachments(monkeypatch, by_mid={
        "111111111111": _Att("doc.pdf", "application/pdf", b"%PDF"),
        "222222222222": _Att("big.mp4", "video/mp4", b"0" * 11),
    })
    uris, warns = asyncio.run(tog._resolve_refs(
        None, [], "chat", urls=[], image_keys=[], user_indexes=[],
        media_ids=["111111111111", "222222222222"]))
    assert uris == []
    assert "unsupported type" in warns[0] and "limit" in warns[1]


def test_reference_paths_generated_and_attachment(monkeypatch, tmp_path):
    clip = tmp_path / "omni_ab12.mp4"
    clip.write_bytes(b"\x00mp4")
    monkeypatch.setattr(tog, "_resolve_source_path",
                        lambda ref: str(clip) if ref == "omni_ab12.mp4" else None)
    _patch_attachments(monkeypatch, by_ref={
        "/app/attachments/chat/m1/photo.jpg": _Att("photo.jpg", "image/jpeg", b"jpg"),
    })
    uris, warns = asyncio.run(tog._resolve_refs(
        None, [], "chat", urls=[], image_keys=[], user_indexes=[], media_ids=[],
        paths=["omni_ab12.mp4", "/app/attachments/chat/m1/photo.jpg", "/etc/passwd"]))
    assert uris[0].startswith("data:video/mp4;base64,")
    assert uris[1].startswith("data:image/jpeg;base64,")
    assert len(warns) == 1 and "/etc/passwd" in warns[0]


def _no_paid_calls(monkeypatch):
    """Any request to RouterAPI or the API key lookup fails the test."""
    def handler(request):
        if "/workspace/" in request.url.path:
            return httpx.Response(404)
        raise AssertionError(f"paid request made: {request.method} {request.url}")
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tog.httpx, "AsyncClient",
                        lambda *a, **kw: real_client(*a, transport=transport, **kw))
    key = AsyncMock(side_effect=AssertionError("api key requested"))
    monkeypatch.setattr(tog, "resolve_router_api_key", key)
    return key


class _Agent:
    _pending_generated_files = []
    def _ctx_get(self, k, default=None): return "chat-ff" if k == "chat_id" else default


def _call(**kw):
    tool_fn = tog.make_generate_omni_video_tool(_Agent(), images=[])
    return asyncio.run(tool_fn.coroutine(prompt="t", **kw))


def test_tool_video_frame_fails_fast(monkeypatch):
    """Video as first frame -> error, no RouterAPI request."""
    _patch_attachments(monkeypatch, by_mid={
        "b44f92eede70": _Att("pasted.png", "image/png", b"\x89PNG"),
        "aaaabbbbcccc": _Att("clip.mp4", "video/mp4", b"\x00\x00mp4"),
    })
    key = _no_paid_calls(monkeypatch)
    out = _call(first_frame_media_id="aaaabbbbcccc",
                reference_media_ids=["b44f92eede70", "aaaabbbbcccc"])
    assert out.startswith("generate_omni_video error (nothing generated, no charge)")
    assert "first_frame is a video" in out and "reference_paths" in out
    assert "Resolved OK: 2 reference(s)" in out
    key.assert_not_called()


def test_tool_missing_ref_fails_fast(monkeypatch):
    """One missing workspace reference among good ones -> error, no charge."""
    _patch_attachments(monkeypatch, by_mid={
        "b44f92eede70": _Att("pasted.png", "image/png", b"\x89PNG"),
    })
    key = _no_paid_calls(monkeypatch)
    out = _call(reference_media_ids=["b44f92eede70"],
                reference_paths=["/tmp/exec/workspaces/ws1/missing.jpg"])
    assert "no charge" in out and "HTTP 404" in out
    assert "Resolved OK: 1 reference(s)" in out
    key.assert_not_called()


def test_tool_unresolved_frame_fails_fast(monkeypatch):
    _patch_attachments(monkeypatch, by_mid={})
    key = _no_paid_calls(monkeypatch)
    out = _call(last_frame_path="/tmp/exec/workspaces/ws1/nope.png")
    assert "no charge" in out and "last_frame not resolved" in out
    key.assert_not_called()


def test_tool_bad_aspect_and_res_fail_fast(monkeypatch):
    key = _no_paid_calls(monkeypatch)
    assert "aspect_ratio '1:1'" in _call(aspect_ratio="1:1")
    assert "resolution '540p'" in _call(resolution="540p")
    key.assert_not_called()


# ---------------------------------------------------------------------------
# Workspace paths: fetched from agent_sandbox directly, no download step
# ---------------------------------------------------------------------------
def _patch_sandbox(monkeypatch, files: dict, seen: list | None = None):
    """files: {"<ws>/<rel>": bytes}; any other path -> 404."""
    def handler(request):
        p = request.url.path
        if seen is not None:
            seen.append(p)
        prefix = "/workspace/"
        if p.startswith(prefix) and "/file/" in p:
            ws, rel = p[len(prefix):].split("/file/", 1)
            data = files.get(f"{ws}/{rel}")
            if data is not None:
                return httpx.Response(200, content=data)
        return httpx.Response(404)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tog.httpx, "AsyncClient",
                        lambda *a, **kw: real_client(*a, transport=transport, **kw))


def test_parse_workspace_path():
    assert tog._parse_workspace_path("/tmp/exec/workspaces/ab12/out/r.png") == ("ab12", "out/r.png")
    assert tog._parse_workspace_path("/tmp/exec/workspaces/ab12/../x/r.png") == (None, None)
    assert tog._parse_workspace_path("/tmp/exec/workspaces/ab12//r.png") == (None, None)
    assert tog._parse_workspace_path("/tmp/exec/workspaces/ab12") == (None, None)


def test_reference_paths_workspace(monkeypatch):
    seen = []
    _patch_sandbox(monkeypatch, {
        "ws1/robots/r1.jpg": b"\xff\xd8jpg1",
        "ws1/robots/r2.png": b"\x89PNG2",
        "ws1/clip.mp4": b"\x00mp4",
    }, seen)
    uris, warns = asyncio.run(tog._resolve_refs(
        None, [], "chat", urls=[], image_keys=[], user_indexes=[], media_ids=[],
        paths=["/tmp/exec/workspaces/ws1/robots/r1.jpg",
               "/tmp/exec/workspaces/ws1/robots/r2.png",
               "/tmp/exec/workspaces/ws1/clip.mp4",
               "/tmp/exec/workspaces/ws1/missing.jpg",
               "/tmp/exec/workspaces/ws1/notes.txt",
               "/tmp/exec/workspaces/ws1/../ws2/x.jpg"]))
    assert [u.split(";")[0] for u in uris] == ["data:image/jpeg", "data:image/png", "data:video/mp4"]
    assert base64.b64decode(uris[2].split(",", 1)[1]) == b"\x00mp4"
    assert len(warns) == 3
    assert "HTTP 404" in warns[0] and "unsupported type" in warns[1] and "invalid" in warns[2]
    # .txt and traversal are rejected before any HTTP request
    assert seen == ["/workspace/ws1/file/robots/r1.jpg", "/workspace/ws1/file/robots/r2.png",
                    "/workspace/ws1/file/clip.mp4", "/workspace/ws1/file/missing.jpg"]


def test_workspace_ref_size_limit(monkeypatch):
    monkeypatch.setattr(tog, "MAX_REF_BYTES", 10)
    _patch_sandbox(monkeypatch, {"ws1/big.mp4": b"0" * 11})
    uri, warn = asyncio.run(tog._workspace_ref("/tmp/exec/workspaces/ws1/big.mp4"))
    assert uri is None and "limit" in warn


def test_tool_workspace_frame_and_refs(monkeypatch):
    """End-to-end: first frame and refs from a workspace in one call."""
    files = {"ws9/start.png": b"\x89PNGstart", "ws9/r1.jpg": b"\xff\xd8r1", "ws9/demo.webm": b"webm"}
    sent = {}

    def handler(request):
        p = request.url.path
        if p.startswith("/workspace/"):
            ws, rel = p[len("/workspace/"):].split("/file/", 1)
            data = files.get(f"{ws}/{rel}")
            return httpx.Response(200, content=data) if data else httpx.Response(404)
        if request.method == "POST":
            sent["body"] = json.loads(request.content)
            return httpx.Response(200, json={"id": "ws-task", "status": "queued"})
        if p.endswith("/content"):
            return httpx.Response(200, content=b"\x00mp4", headers={"content-type": "video/mp4"})
        return httpx.Response(200, json={"id": "ws-task", "status": "succeeded"})

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tog.httpx, "AsyncClient",
                        lambda *a, **kw: real_client(*a, transport=transport, **kw))
    monkeypatch.setattr(tog, "get_router_api_config",
                        lambda: {"api_key": "k", "base_url": "https://router.test/api/v1"})
    monkeypatch.setattr(tog, "resolve_router_api_key", AsyncMock(side_effect=lambda a: ("k", None)))
    monkeypatch.setattr(tog, "OMNI_WAIT_SEC", 60)
    monkeypatch.setattr(tog, "POLL_INTERVAL_SEC", 0)

    async def fake_upload(path, chat_id):
        return "catchpm/omni/ws.mp4"
    monkeypatch.setattr(tog.obs_file_storage, "upload_user_file", fake_upload)

    class FakeAgent:
        _pending_generated_files = []
        def _ctx_get(self, k, default=None): return "chat-ws" if k == "chat_id" else default

    import tempfile
    monkeypatch.setattr(tog, "GENERATED_ROOT", tempfile.mkdtemp())
    tool_fn = tog.make_generate_omni_video_tool(FakeAgent(), images=[])
    out = asyncio.run(tool_fn.coroutine(
        prompt="ws test",
        first_frame_path="/tmp/exec/workspaces/ws9/start.png",
        reference_paths=["/tmp/exec/workspaces/ws9/r1.jpg", "/tmp/exec/workspaces/ws9/demo.webm"]))
    body = sent["body"]
    assert "Warnings" not in out
    assert json.dumps(body["frame_images"]).count("data:image/png;base64,") == 1
    assert [r["type"] for r in body["input_references"]] == ["image_url", "video_url"]
