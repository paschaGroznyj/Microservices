"""generate_heygen_video / generate_veo_video: матрица моделей, кадры, референсы.

Сеть подменена через httpx.MockTransport: POST /videos -> id, поллинг ->
completed, /content -> байты mp4. Проверяется payload, ушедший в RouterAPI.
"""
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import httpx
import pytest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
os.environ.setdefault("FERNET_KEY", base64.urlsafe_b64encode(b"0" * 32).decode())

from agent.tools.content import _video_common as vc  # noqa: E402
from agent.tools.content import tool_video_heygen as th  # noqa: E402
from agent.tools.content import tool_video_veo as tv  # noqa: E402
from agent.core import media_jobs  # noqa: E402


class FakeRedis:
    """In-memory замена Redis для media_jobs: тесты не трогают общий Redis."""

    def __init__(self):
        self.d = {}

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.d:
            return None
        self.d[k] = v
        return True

    async def get(self, k):
        return self.d.get(k)

    async def delete(self, *ks):
        return sum(1 for k in ks if self.d.pop(k, None) is not None)

FIRST = "https://img.test/first.png"
LAST = "https://img.test/last.png"


class FakeAgent:
    db = None
    current_chat_id = 1

    def __init__(self):
        self._pending_generated_files = []

    def _ctx_get(self, key, default=None):
        return default


@pytest.fixture
def tools(monkeypatch, tmp_path):
    sent = []

    def handler(req: httpx.Request):
        if req.method == "POST":
            sent.append(json.loads(req.content))
            return httpx.Response(200, json={"id": f"task{len(sent)}"})
        if req.url.path.endswith("/content"):
            return httpx.Response(200, content=b"\x00mp4")
        return httpx.Response(200, json={"status": "completed"})

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def client(*a, **kw):
        kw.pop("transport", None)
        return real_client(*a, transport=transport, **kw)

    monkeypatch.setattr(vc.httpx, "AsyncClient", client)
    monkeypatch.setattr(vc, "get_router_api_config",
                        lambda: {"api_key": "k", "base_url": "https://router.test/api/v1"})
    key = {"value": ("k", None)}
    monkeypatch.setattr(vc, "resolve_router_api_key", AsyncMock(side_effect=lambda a: key["value"]))
    monkeypatch.setattr(vc, "GENERATED_ROOT", str(tmp_path))
    fake = FakeRedis()

    async def _fake_r():
        return fake
    monkeypatch.setattr(media_jobs, "_r", _fake_r)
    monkeypatch.setattr(vc.obs_file_storage, "GENERATED_FILES_ROOT", str(tmp_path))
    monkeypatch.setattr(vc.obs_file_storage, "upload_user_file",
                        AsyncMock(return_value="catchpm/1/media_x__video.mp4"))
    monkeypatch.setattr(vc, "POLL_INTERVAL_SEC", 0)

    agent = FakeAgent()
    imgs = [{"b64": "QkJCQg==", "mime_type": "image/jpeg"}]
    built = {"heygen": th.make_generate_heygen_video_tool(agent, images=imgs),
             "veo": tv.make_generate_veo_video_tool(agent, images=imgs)}

    def make(name):
        def call(**kw):
            n = len(sent)
            out = asyncio.run(built[name].ainvoke({"prompt": "a cat walks", **kw}))
            return out, (sent[-1] if len(sent) > n else None)
        return call

    ns = type("T", (), {})()
    ns.heygen, ns.veo, ns.key, ns.sent = make("heygen"), make("veo"), key, sent
    return ns


@pytest.fixture
def veo(tools):
    return tools.veo


@pytest.fixture
def heygen(tools):
    return tools.heygen


def frame_types(payload):
    return [(f["frame_type"], f["image_url"]["url"]) for f in payload.get("frame_images", [])]


# ---------------------------------------------------------------- tool names
def test_tool_names():
    a = FakeAgent()
    assert th.make_generate_heygen_video_tool(a).name == "generate_heygen_video"
    assert tv.make_generate_veo_video_tool(a).name == "generate_veo_video"
    assert vc.make_check_video_status_tool(a).name == "check_video_status"


def test_veo_disabled_in_settings_heygen_enabled():
    from agent.core import settings
    from agent import event_loop as el
    media = settings.TOOLS_SETTINGS["media_gen"]
    assert "generate_heygen_video" in media and "check_video_status" in media
    assert "generate_veo_video" not in media
    assert not any(n in media for s in settings.TOOLS_SETTINGS.values() for n in s if n == "generate_video")
    assert "generate_veo_video" in settings.TOOL_DESCRIPTIONS
    assert {"generate_heygen_video", "generate_veo_video"} <= el.STATEFUL_TOOLS


# ---------------------------------------------------------------- veo models
@pytest.mark.parametrize("name", ["lite", "google-lite", "veo-lite", " LITE ",
                                  "google_lite", "google/veo-3.1-lite"])
def test_lite_aliases_hit_lite_model(veo, name):
    out, p = veo(model=name)
    assert p["model"] == "google/veo-3.1-lite"
    assert "veo-lite" in out


@pytest.mark.parametrize("name", [None, "fast", "google", "veo", "google/veo-3.1-fast"])
def test_fast_default_and_aliases(veo, name):
    kw = {} if name is None else {"model": name}
    _, p = veo(**kw)
    assert p["model"] == "google/veo-3.1-fast"


def test_unknown_veo_model_lists_choices(veo):
    out, p = veo(model="sora")
    assert p is None
    assert "generate_veo_video error" in out and "fast, lite" in out


def test_veo_rejects_heygen(veo):
    out, p = veo(model="heygen")
    assert p is None and "unknown model" in out


def test_lite_defaults_and_clamps(veo):
    _, p = veo(model="lite")
    assert (p["aspect_ratio"], p["resolution"], p["duration"]) == ("16:9", "720p", 8)
    assert p["generate_audio"] is True

    # тот же payload после клампа -> дедуп, поэтому промпт другой
    _, p = veo(prompt="a dog", model="lite", resolution="4K", duration=10, aspect_ratio="1:1")
    assert (p["aspect_ratio"], p["resolution"], p["duration"]) == ("16:9", "720p", 8)

    _, p = veo(model="lite", resolution="1080p", duration=5,
               aspect_ratio="9:16", generate_audio=False)
    assert (p["aspect_ratio"], p["resolution"], p["duration"]) == ("9:16", "1080p", 4)
    assert p["generate_audio"] is False


def test_fast_keeps_4k(veo):
    _, p = veo(resolution="4K")
    assert p["resolution"] == "4K"


# ---------------------------------------------------------------- veo frames
@pytest.mark.parametrize("m", ["fast", "lite"])
def test_first_and_last_frame(veo, m):
    out, p = veo(model=m, first_frame_image_url=FIRST, last_frame_image_url=LAST, duration=8)
    assert frame_types(p) == [("first_frame", FIRST), ("last_frame", LAST)]
    assert all(f["type"] == "image_url" for f in p["frame_images"])
    assert "Frames: first+last" in out
    assert "Notes:" not in out


def test_last_frame_only(veo):
    _, p = veo(model="lite", last_frame_image_url=LAST)
    assert frame_types(p) == [("last_frame", LAST)]


def test_last_frame_from_user_image_index_zero(veo):
    _, p = veo(model="lite", first_frame_image_url=FIRST, last_frame_user_image_index=0)
    assert frame_types(p)[1] == ("last_frame", "data:image/jpeg;base64,QkJCQg==")


def test_last_frame_url_wins_over_other_sources(veo):
    _, p = veo(last_frame_image_url=LAST, last_frame_user_image_index=0)
    assert frame_types(p) == [("last_frame", LAST)]


def test_last_frame_unresolvable_is_noted(veo):
    out, p = veo(model="lite", first_frame_image_url=FIRST, last_frame_user_image_index=7)
    assert frame_types(p) == [("first_frame", FIRST)]
    assert "last frame source could not be resolved" in out


@pytest.mark.parametrize("empty", ["", "   "])
def test_blank_last_frame_is_not_given(veo, empty):
    out, p = veo(last_frame_image_url=empty)
    assert "frame_images" not in p
    assert "Notes:" not in out


def test_no_frames_no_key(veo):
    out, p = veo()
    assert "frame_images" not in p
    assert "Frames:" not in out


# ---------------------------------------------------------------- veo references
def test_lite_drops_references(veo):
    out, p = veo(model="lite", first_frame_image_url=FIRST,
                 reference_image_urls=["https://r/1.png", "https://r/2.png"])
    assert "input_references" not in p
    assert frame_types(p) == [("first_frame", FIRST)]
    assert "2 reference image(s) dropped" in out


def test_fast_caps_references_at_three(veo):
    urls = [f"https://r/{i}.png" for i in range(5)]
    out, p = veo(reference_image_urls=urls)
    assert [r["image_url"]["url"] for r in p["input_references"]] == urls[:3]
    assert "references cut from 5 to 3" in out


def test_fast_three_references_untouched(veo):
    urls = [f"https://r/{i}.png" for i in range(3)]
    out, p = veo(reference_image_urls=urls)
    assert len(p["input_references"]) == 3
    assert "Notes:" not in out


# ---------------------------------------------------------------- heygen
def test_heygen_defaults(heygen):
    out, p = heygen()
    assert p["model"] == "heygen/heygen-video-1"
    assert (p["aspect_ratio"], p["resolution"], p["duration"]) == ("16:9", "480p", 5)
    assert "generate_audio" not in p and "frame_images" not in p
    assert "heygen-video" in out


def test_heygen_clamps_duration(heygen):
    _, p = heygen(duration=15)
    assert p["duration"] == 10
    _, p = heygen(duration=2, aspect_ratio="21:9", resolution="768p")
    assert (p["duration"], p["aspect_ratio"], p["resolution"]) == (5, "21:9", "768p")


def test_heygen_first_frame_and_seed(heygen):
    out, p = heygen(first_frame_image_url=FIRST, seed="42")
    assert frame_types(p) == [("first_frame", FIRST)]
    assert p["seed"] == 42
    assert "Frames: first" in out


@pytest.mark.parametrize("name", ["veo", "google", "lite"])
def test_heygen_rejects_veo_modes(heygen, name):
    out, p = heygen(mode=name)
    assert p is None and "unknown mode" in out


def test_heygen_references_uncapped(heygen):
    urls = [f"https://r/{i}.png" for i in range(5)]
    _, p = heygen(reference_image_urls=urls)
    assert len(p["input_references"]) == 5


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


def test_heygen_url_refs_typed_by_extension(heygen):
    _, p = heygen(reference_image_urls=[
        "https://r/hero.png", "https://r/clip.MP4?sig=1", "https://r/track.wav",
        "data:audio/mpeg;base64,AA", "data:video/webm;base64,AA"])
    assert [r["type"] for r in p["input_references"]] == [
        "image_url", "video_url", "audio_url", "audio_url", "video_url"]
    for r in p["input_references"]:
        assert set(r) == {"type", r["type"]} and r[r["type"]]["url"]


def test_heygen_media_ids_and_paths_video_audio(heygen, monkeypatch, tmp_path):
    from agent.tools.content import tool_generate_omni as tog
    track = tmp_path / "voice_ab12.mp3"
    track.write_bytes(b"ID3")
    monkeypatch.setattr(tog, "_resolve_source_path",
                        lambda ref: str(track) if ref == "voice_ab12.mp3" else None)
    _patch_attachments(monkeypatch, by_mid={
        "111111111111": _Att("clip.mp4", "video/mp4", b"\x00mp4"),
        "222222222222": _Att("doc.pdf", "application/pdf", b"%PDF"),
    }, by_ref={"/app/attachments/chat/m1/song.ogg": _Att("song.ogg", "audio/ogg", b"Ogg")})
    out, p = heygen(reference_media_ids=["111111111111", "222222222222"],
                    reference_paths=["voice_ab12.mp3", "/app/attachments/chat/m1/song.ogg",
                                     "/etc/passwd"])
    refs = p["input_references"]
    assert [r["type"] for r in refs] == ["video_url", "audio_url", "audio_url"]
    assert refs[0]["video_url"]["url"].startswith("data:video/mp4;base64,")
    assert refs[1]["audio_url"]["url"].startswith("data:audio/mpeg;base64,")
    assert "unsupported type" in out and "/etc/passwd" in out


def test_heygen_workspace_audio_ref(heygen, monkeypatch):
    from agent.tools.content import tool_generate_omni as tog

    def handler(req):
        assert req.url.path == "/workspace/ab12cd/file/output/music.wav"
        return httpx.Response(200, content=b"RIFF")
    real = httpx.AsyncClient

    def client(*a, **kw):
        kw.pop("transport", None)
        return real(*a, transport=httpx.MockTransport(handler), **kw)
    monkeypatch.setattr(tog.httpx, "AsyncClient", client)
    uri, w = asyncio.run(tog._workspace_ref("/tmp/exec/workspaces/ab12cd/output/music.wav",
                                            tog.REF_KINDS_AV))
    assert w is None and uri.startswith("data:audio/")
    # omni по умолчанию аудио не берёт
    uri, w = asyncio.run(tog._workspace_ref("/tmp/exec/workspaces/ab12cd/output/music.wav"))
    assert uri is None and "need image or video" in w


def test_avatar_ignores_reference_paths(heygen):
    out, p = heygen(mode="avatar", first_frame_image_url=FIRST, reference_paths=["x.mp4"])
    assert p["input_references"] == [{"type": "image_url", "image_url": {"url": FIRST}}]
    assert "reference_paths ignored" in out


@pytest.mark.parametrize("name", ["avatar", "avatar-iv", "heygen/avatar-iv"])
def test_avatar_face_tts(heygen, name):
    out, p = heygen(mode=name, first_frame_image_url=FIRST)
    assert p["model"] == "heygen/avatar-iv"
    assert "frame_images" not in p and "duration" not in p
    assert p["input_references"] == [{"type": "image_url", "image_url": {"url": FIRST}}]
    assert p["provider"]["options"]["heygen"]["voice_id"] == th.DEFAULT_AVATAR_VOICE_ID


def test_avatar_lipsync_url(heygen):
    _, p = heygen(mode="avatar", reference_image_urls=[FIRST], avatar_audio_url="https://a/x.mp3")
    assert p["input_references"][1] == {"type": "audio_url", "audio_url": {"url": "https://a/x.mp3"}}
    assert "provider" not in p


def test_avatar_needs_face(heygen):
    out, p = heygen(mode="avatar")
    assert p is None and "avatar needs a face image" in out


# ---------------------------------------------------------------- matrix / key
@pytest.mark.parametrize("mod,table,aliases", [
    (th, "PROVIDERS", "MODE_ALIASES"), (tv, "MODELS", "MODEL_ALIASES")])
def test_matrix_shape(mod, table, aliases):
    t, al = getattr(mod, table), getattr(mod, aliases)
    for key, prov in t.items():
        assert {"model", "refs", "max_refs"} <= prov.keys(), key
        assert prov["default_aspect"] in prov["aspect"], key
        assert prov["default_resolution"] in prov["resolution"], key
    for alias, target in al.items():
        assert target in t, alias


def test_matrices_do_not_overlap():
    hm = {p["model"] for p in th.PROVIDERS.values()}
    vm = {p["model"] for p in tv.MODELS.values()}
    assert all(m.startswith("heygen/") for m in hm)
    assert all(m.startswith("google/") for m in vm)
    lite = tv.MODELS["lite"]
    assert lite["model"] == "google/veo-3.1-lite" and "4K" not in lite["resolution"]
    assert lite["refs"] is False


def test_same_prompt_different_tools_are_separate_tasks(tools):
    tools.heygen()
    out, _ = tools.veo()
    assert len(tools.sent) == 2 and "NOT charged again" not in out


@pytest.mark.parametrize("which", ["heygen", "veo"])
def test_no_personal_key_blocks_request(tools, which):
    """Без личного ключа (и не админ) в RouterAPI ничего не уходит."""
    from agent.core.user_secrets import NO_KEY_MSG
    tools.key["value"] = (None, NO_KEY_MSG)
    out, payload = getattr(tools, which)()
    assert f"generate_{which}_video error" in out and NO_KEY_MSG in out
    assert payload is None
