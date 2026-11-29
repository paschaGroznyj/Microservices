"""agent.media.attachments: хранение вложений и общий резолвер."""
import asyncio
import importlib
import os
import time

import pytest


@pytest.fixture
def att(tmp_path, monkeypatch):
    monkeypatch.setenv("ATTACHMENTS_ROOT", str(tmp_path / "attachments"))
    from agent.media import attachments
    importlib.reload(attachments)
    store = {}

    async def get_media(chat_id, mid):
        return store.get((str(chat_id), mid), (None, None))

    from agent.media import media_store
    monkeypatch.setattr(media_store, "get_media", get_media)

    async def no_obs(chat_id, path):
        return False
    monkeypatch.setattr(attachments, "_from_obs", no_obs)
    attachments._test_store = store
    yield attachments
    monkeypatch.delenv("ATTACHMENTS_ROOT")
    importlib.reload(attachments)


def run(c):
    return asyncio.run(c)


def test_save_layout_and_path_resolve(att):
    p = att.save("chat-a", "msg-1-abc", "IMG_1.jpg", b"jpeg")
    assert p == os.path.join(att.ATTACHMENTS_ROOT, "chat-a", "msg-1-abc", "IMG_1.jpg")
    a, err = run(att.resolve("chat-a", p))
    assert err is None and a.read() == b"jpeg" and a.path == p


def test_bare_name_only_in_own_chat(att):
    att.save("chat-a", "msg-1", "IMG_1.jpg", b"mine")
    att.save("chat-b", "msg-2", "IMG_1.jpg", b"theirs")
    a, err = run(att.resolve("chat-a", "IMG_1.jpg"))
    assert a.read() == b"mine"
    a, err = run(att.resolve("chat-c", "IMG_1.jpg"))
    assert a is None and "не найдено" in err


def test_foreign_chat_path_rejected(att):
    p = att.save("chat-b", "msg-2", "doc.pdf", b"x")
    a, err = run(att.resolve("chat-a", p))
    assert a is None and "не вложение этого чата" in err


def test_ambiguous_name_lists_candidates(att):
    att.save("chat-a", "msg-1", "a.png", b"1")
    att.save("chat-a", "msg-2", "a.png", b"2")
    a, err = run(att.resolve("chat-a", "a.png"))
    assert a is None and "msg-1" in err and "msg-2" in err


def test_media_id_redis_first_then_disk(att):
    p = att.save("chat-a", "msg-1", "v.mp4", b"disk", media_id="0123456789ab")
    att._test_store[("chat-a", "0123456789ab")] = (b"redis", {"name": "v.mp4", "mime": "video/mp4"})
    a, _ = run(att.resolve_media_id("chat-a", "0123456789ab"))
    assert a.read() == b"redis" and a.path == p
    att._test_store.clear()                      # blob вытеснен/истёк
    a, err = run(att.resolve_media_id("chat-a", "0123456789ab"))
    assert err is None and a.read() == b"disk"
    a, err = run(att.resolve("chat-a", "0123456789ab"))   # media_id через общий resolve
    assert a.read() == b"disk"


def test_media_id_other_chat_not_visible(att):
    att.save("chat-a", "msg-1", "v.mp4", b"disk", media_id="0123456789ab")
    a, err = run(att.resolve_media_id("chat-b", "0123456789ab"))
    assert a is None


def test_error_hint_lists_chat_files(att):
    att.save("chat-a", "msg-1", "photo.jpg", b"1")
    a, err = run(att.resolve("chat-a", "nope.jpg"))
    assert "photo.jpg" in err


def test_materialize_from_redis_only(att):
    att._test_store[("chat-a", "aaaaaaaaaaaa")] = (b"r", {"name": "n.png", "mime": "image/png"})
    a, _ = run(att.resolve_media_id("chat-a", "aaaaaaaaaaaa"))
    path = run(att.materialize("chat-a", a))
    assert open(path, "rb").read() == b"r" and att._in_chat(path, "chat-a")


def test_sweep_removes_old_and_empty_dirs(att):
    old = att.save("chat-a", "msg-1", "old.txt", b"1", media_id="bbbbbbbbbbbb")
    new = att.save("chat-a", "msg-2", "new.txt", b"2")
    t = time.time() - att.ATTACHMENTS_TTL_SECONDS - 10
    os.utime(old, (t, t))
    assert att.sweep() == 1
    assert not os.path.exists(os.path.dirname(old)) and os.path.exists(new)


def test_obs_key_unchanged_for_attachments(att):
    from agent.core import obs_file_storage as obs
    importlib.reload(obs)
    p = att.save("chat-a", "msg-1-abc", "IMG.jpg", b"1")
    assert obs.build_obs_key(p, "chat-a") == "catchpm/chat-a/msg-1-abc__IMG.jpg"
    assert obs.has_unique_obs_key(p)
