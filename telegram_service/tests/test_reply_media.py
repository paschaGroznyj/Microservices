import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from telegram import Bot, Update


def run(coro):
    return asyncio.run(coro)


def media(file_id="original", **kwargs):
    return SimpleNamespace(file_id=file_id, file_unique_id=file_id, file_size=4,
                           **kwargs)


def message(**kwargs):
    return SimpleNamespace(reply_to_message=SimpleNamespace(**kwargs))


@pytest.mark.parametrize("kind,suffix", [
    ("photo", ".jpg"), ("document", ""), ("video", ".mp4"),
    ("voice", ".ogg"), ("audio", ".mp3"), ("animation", ".mp4"),
    ("video_note", ".mp4"), ("sticker", ".webp"),
])
def test_direct_reply_media_types(bot, monkeypatch, kind, suffix):
    original = media(is_video=False, is_animated=False)
    msg = message(**{kind: [media("small"), original] if kind == "photo" else original})
    download = AsyncMock(return_value=b"original")
    monkeypatch.setattr(bot, "safe_download", download)
    items = run(bot._with_reply_media(msg))
    assert items == [{"file_b64": base64.b64encode(b"original").decode(),
                      "file_name": f"{kind}_original{suffix}"}]
    download.assert_awaited_once_with(original)


def test_reply_filename_is_basename(bot, monkeypatch):
    monkeypatch.setattr(bot, "safe_download", AsyncMock(return_value=b"pdf"))
    items = run(bot._with_reply_media(message(document=media(file_name="../report.pdf"))))
    assert items[0]["file_name"] == "report.pdf"


@pytest.mark.parametrize("reply", [None, SimpleNamespace(contact="unsupported"),
    SimpleNamespace(reply_to_message=SimpleNamespace(document=media()))])
def test_unsupported_and_nested_replies_are_not_downloaded(bot, monkeypatch, reply):
    download = AsyncMock()
    monkeypatch.setattr(bot, "safe_download", download)
    assert run(bot._with_reply_media(SimpleNamespace(reply_to_message=reply))) == []
    download.assert_not_awaited()


@pytest.mark.parametrize("failure", ["size", "actual_size", "empty", "error", "timeout"])
def test_reply_failures_are_nonfatal(bot, monkeypatch, failure):
    monkeypatch.setattr(bot, "MAX_FILE_SIZE", 8)
    original = media()
    if failure == "size":
        original.file_size = 9
    data = b"x" * 9 if failure == "actual_size" else b""
    download = AsyncMock(return_value=data)
    if failure in ("error", "timeout"):
        download.side_effect = RuntimeError("unavailable") if failure == "error" else asyncio.TimeoutError()
    monkeypatch.setattr(bot, "safe_download", download)
    own = [{"file_b64": "b3du", "file_name": "own.txt"}]
    assert run(bot._with_reply_media(message(document=original), own)) == own
    if failure == "size":
        download.assert_not_awaited()


def test_reply_download_has_overall_deadline(bot, monkeypatch):
    download = AsyncMock(return_value=b"original")
    monkeypatch.setattr(bot, "safe_download", download)
    wait_for = asyncio.wait_for
    calls = []

    async def bounded(coro, timeout):
        calls.append(timeout)
        return await wait_for(coro, timeout)

    monkeypatch.setattr(bot.asyncio, "wait_for", bounded)
    run(bot._with_reply_media(message(document=media())))
    assert calls == [25]


@pytest.mark.parametrize("count", [0, 1, 9, 10, 11])
def test_current_files_take_priority_at_dispatch_limit(bot, monkeypatch, count):
    download = AsyncMock(return_value=b"reply")
    monkeypatch.setattr(bot, "safe_download", download)
    own = [{"file_b64": str(i), "file_name": f"{i}.txt"} for i in range(count)]
    result = run(bot._with_reply_media(message(document=media()), own))
    assert result[:min(count, 10)] == own[:10]
    assert len(result) == min(count + 1, 10)
    assert len(own) == count
    assert download.await_count == (count < 10)


def test_same_file_not_appended_twice(bot, monkeypatch):
    monkeypatch.setattr(bot, "safe_download", AsyncMock(return_value=b"same"))
    own = [{"file_b64": base64.b64encode(b"same").decode(), "file_name": "own.txt"}]
    assert run(bot._with_reply_media(message(document=media()), own)) == own


@pytest.fixture
def route(bot, fake_redis, monkeypatch):
    fake_redis.get.return_value = None
    fake_redis.execute_command = AsyncMock(return_value=None)
    for name, value in {
        "is_allowed": True, "pop_forward": None, "buffer_flush": [],
        "reactions_feedback_flush": "", "post_already_dispatched": False,
        "get_chat_settings": {"trigger_mode": "mention"},
        "orchestrator_allowed": True, "orchestrator_should_respond": False,
        "buffer_lines": ["context"], "buffer_push": None,
        "ensure_session": "selected-session", "touch_session_title": None,
        "transcribe_voice_remote": "transcribed voice",
    }.items():
        monkeypatch.setattr(bot, name, AsyncMock(return_value=value))
    monkeypatch.setattr(bot, "TG_ALBUM_DEBOUNCE", 0.01)
    monkeypatch.setattr(bot, "_album_buffers", {})
    monkeypatch.setattr(bot, "_thinking_messages", {})
    monkeypatch.setattr(Bot, "send_message", AsyncMock(return_value=SimpleNamespace(message_id=99)))
    downloads = []

    async def get_file(self, file_id, **kwargs):
        downloads.append(file_id)
        return SimpleNamespace(download_as_bytearray=AsyncMock(return_value=file_id.encode()))

    monkeypatch.setattr(Bot, "get_file", get_file)
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={})

    client = httpx.AsyncClient
    monkeypatch.setattr(bot.httpx, "AsyncClient", lambda **kw: client(
        **dict(kw, transport=httpx.MockTransport(handle))))
    tg = Bot("123:TEST")
    return SimpleNamespace(bot=bot, tg=tg, context=SimpleNamespace(bot=SimpleNamespace(username="agent")),
                           downloads=downloads, requests=requests)


def update(route, kind="text", *, gid=None, mid=1, chat=10, text=None,
           reply=True, reply_kind="document", reply_bot=False, forward=False):
    user = {"id": 7, "is_bot": False, "first_name": "User", "username": "user"}
    original = {"file_id": "original", "file_unique_id": "original", "file_size": 8,
                "width": 10, "height": 10, "duration": 1, "file_name": "original.pdf",
                "length": 10, "is_animated": False, "is_video": False, "type": "regular"}
    raw = {"message_id": mid, "date": 1, "chat": {"id": chat, "type": "private" if chat > 0 else "supergroup"},
           "from": user, "media_group_id": gid}
    if reply:
        raw["reply_to_message"] = {
            "message_id": 100, "date": 1, "chat": raw["chat"],
            "from": dict(user, username="agent" if reply_bot else "someone"),
            "caption": "Original caption", reply_kind: [original] if reply_kind == "photo" else original,
        }
    if kind == "text":
        raw["text"] = text if text is not None else "Describe this original attachment"
    else:
        own = dict(original, file_id=f"own{mid}", file_unique_id=f"own{mid}", file_name=f"own{mid}.pdf")
        raw[kind] = [own] if kind == "photo" else own
        raw["caption"] = text if text is not None else "Current caption"
    if forward:
        raw["forward_origin"] = {"type": "hidden_user", "date": 1, "sender_user_name": "Source"}
    return Update.de_json({"update_id": mid, "message": raw}, route.tg)


async def deliver(route, kind="text", **kwargs):
    handler = {"text": route.bot.on_text_message, "photo": route.bot.on_photo,
               "document": route.bot.on_document, "voice": route.bot.on_voice}[kind]
    await handler(update(route, kind, **kwargs), route.context)


async def drain(route):
    tasks = [buf["task"] for buf in route.bot._album_buffers.values()]
    if tasks:
        await asyncio.gather(*tasks)
    assert route.bot._album_buffers == {}


def sent(route):
    return [json.loads(req.content) for req in route.requests if req.url.path == "/send_message"]


def uploads(route):
    return [req for req in route.requests if req.url.path == "/web/upload_files"]


@pytest.mark.parametrize("kind,album", [("text", False), ("photo", False),
    ("document", False), ("photo", True), ("document", True), ("voice", False)])
def test_handlers_reach_real_dispatch_and_upload(route, kind, album):
    async def scenario():
        await deliver(route, kind, gid="album" if album else None)
        if album:
            await deliver(route, kind, gid="album", mid=2)
        await drain(route)

    run(scenario())
    payload, = sent(route)
    upload, = uploads(route)
    assert payload["has_files"] is True
    assert payload["chat_id"] == "selected-session"
    assert payload["tg_chat_id"] == "10"
    assert payload["message_id"].encode() in upload.content
    assert b"selected-session" in upload.content
    assert upload.content.count(b'filename="original.pdf"') == 1
    own_count = 0 if kind in ("text", "voice") else 2 if album else 1
    assert upload.content.count(b'filename=') == own_count + 1
    assert route.downloads.count("original") == 1
    if kind != "voice":
        assert "Original caption" in payload["message"]
        if kind != "text":
            assert "Current caption" in payload["message"]


@pytest.mark.parametrize("reply_kind", ["photo", "document", "video", "voice", "audio", "animation", "video_note", "sticker"])
def test_text_reply_media_uploads_supported_types(route, reply_kind):
    run(deliver(route, reply_kind=reply_kind))
    assert sent(route)[0]["has_files"] is True
    assert len(uploads(route)) == 1
    assert route.downloads == ["original"]


@pytest.mark.parametrize("kind", ["text", "photo", "document", "voice"])
@pytest.mark.parametrize("gate", ["allowlist", "mention", "orchestrator"])
def test_no_download_before_routing_approval(route, kind, gate):
    if gate == "allowlist":
        route.bot.is_allowed.return_value = False
    if gate == "orchestrator":
        route.bot.get_chat_settings.return_value = {"trigger_mode": "orchestrator"}
    run(deliver(route, kind, chat=-10))
    assert route.downloads == []
    assert route.requests == []


def test_orchestrator_approved_reply_downloads_after_decision(route):
    route.bot.get_chat_settings.return_value = {"trigger_mode": "orchestrator"}

    async def approve(*args):
        assert route.downloads == []
        return True

    route.bot.orchestrator_should_respond.side_effect = approve
    run(deliver(route, chat=-10))
    assert route.downloads == ["original"]
    assert sent(route)[0]["has_files"] is True


def test_short_tag_reply_does_not_wait_for_forward(route, monkeypatch):
    stash = AsyncMock()
    monkeypatch.setattr(route.bot, "stash_tag", stash)
    run(deliver(route, chat=-10, text="@agent что думаешь?"))
    stash.assert_not_awaited()
    assert route.downloads == ["original"]
    assert sent(route)[0]["has_files"] is True


@pytest.mark.parametrize("kind", ["photo", "document"])
@pytest.mark.parametrize("count", [2, 9, 10, 11])
def test_album_reply_once_and_current_files_have_priority(route, kind, count):
    async def scenario():
        for mid in range(1, count + 1):
            await deliver(route, kind, gid="album", mid=mid)
        await drain(route)

    run(scenario())
    assert len(sent(route)) == 1
    upload, = uploads(route)
    assert upload.content.count(b'filename=') == min(count + 1, 10)
    assert route.downloads.count("original") == (count < 10)


def test_document_fallback_buffer_merges_reply_once(route):
    async def scenario():
        await deliver(route, "document", mid=1, reply=False)
        await deliver(route, "document", mid=2)
        await deliver(route, "document", mid=3)
        await drain(route)

    run(scenario())
    assert len(sent(route)) == 1
    assert route.downloads.count("original") == 1
    assert uploads(route)[0].content.count(b'filename=') == 4


def test_forward_stash_attachment_and_reply_media_are_both_uploaded(route):
    route.bot.pop_forward.return_value = {"author": "Source", "text": "Forwarded text",
        "file_b64": base64.b64encode(b"forward").decode(), "file_name": "forward.jpg"}
    run(deliver(route))
    assert "Forwarded text" in sent(route)[0]["message"]
    assert b'filename="forward.jpg"' in uploads(route)[0].content
    assert b'filename="original.pdf"' in uploads(route)[0].content


def test_unapproved_forward_keeps_existing_stash_path(route, monkeypatch):
    forward = AsyncMock()
    monkeypatch.setattr(route.bot, "handle_incoming_forward", forward)
    run(deliver(route, chat=-10, forward=True))
    forward.assert_awaited_once()
    assert route.downloads == []
    assert route.requests == []


@pytest.mark.parametrize("kind", ["text", "photo", "document"])
def test_reply_download_error_still_dispatches_current_content(route, monkeypatch, kind):
    real_download = route.bot.safe_download

    async def download(media):
        if media.file_id == "original":
            raise RuntimeError("Telegram unavailable")
        return await real_download(media)

    monkeypatch.setattr(route.bot, "safe_download", download)

    async def scenario():
        await deliver(route, kind)
        await drain(route)

    run(scenario())
    assert len(sent(route)) == 1
    assert sent(route)[0]["has_files"] is (kind != "text")
    assert len(uploads(route)) == (kind != "text")


@pytest.mark.parametrize("kind", ["photo", "document"])
def test_approved_group_album_continues_without_repeated_tag(route, kind):
    async def run():
        await deliver(route, kind, gid="same", mid=1, chat=-10, text="@agent inspect")
        await deliver(route, kind, gid="same", mid=2, chat=-10, text="", reply=False)
        await drain(route)
    asyncio.run(run())
    assert route.downloads.count("original") == 1
    assert "own1" in route.downloads and "own2" in route.downloads
    assert len(sent(route)) == 1
    assert len(uploads(route)) == 1


@pytest.mark.parametrize("kind", ["photo", "document"])
def test_group_album_approval_does_not_leak_between_chats(route, kind):
    async def run():
        await deliver(route, kind, gid="same", mid=1, chat=-10, text="@agent inspect")
        await deliver(route, kind, gid="same", mid=2, chat=-20, text="", reply=False)
        await drain(route)
    asyncio.run(run())
    assert "own1" in route.downloads and "own2" not in route.downloads
    assert len(sent(route)) == 1


@pytest.mark.parametrize("kind", ["photo", "document"])
def test_private_albums_with_same_group_id_are_isolated(route, kind):
    async def run():
        await deliver(route, kind, gid="same", mid=1, chat=10)
        await deliver(route, kind, gid="same", mid=2, chat=20)
        await drain(route)
    asyncio.run(run())
    assert len(sent(route)) == 2
    assert len(uploads(route)) == 2
    assert route.downloads.count("original") == 2
