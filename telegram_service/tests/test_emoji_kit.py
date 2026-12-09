"""emoji_kit: разбор custom emoji, словарь слотов, админские команды /emoji*."""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Chat, Message, MessageEntity, Sticker, User
from telegram.error import BadRequest
from telegram.ext import ApplicationHandlerStop, CommandHandler, MessageHandler

import emoji_kit as ek

ADMIN, OTHER = 111, 222


def _msg(text, emojis=(), uid=ADMIN, chat_type="private", reply=None, sticker=None, bot=None):
    """emojis: [(символ, id)] идут после text через пробел; offset в UTF-16."""
    ents, full = [], text
    if text.startswith("/"):
        cmd = text.split()[0]
        ents.append(MessageEntity(MessageEntity.BOT_COMMAND, 0, len(cmd)))
    for ch, eid in emojis:
        full += " "
        off = len(full.encode("utf-16-le")) // 2
        full += ch
        ents.append(MessageEntity(MessageEntity.CUSTOM_EMOJI, off,
                                  len(ch.encode("utf-16-le")) // 2, custom_emoji_id=eid))
    m = Message(1, datetime.now(timezone.utc), Chat(uid, chat_type),
                from_user=User(uid, "P", False), text=full if not sticker else None,
                entities=ents if not sticker else None,
                reply_to_message=reply, sticker=sticker)
    if bot is not None:
        m.set_bot(bot)
        if reply is not None:
            reply.set_bot(bot)
    return m


def _bot():
    b = MagicMock(name="bot")
    b.send_message = AsyncMock()
    b.send_document = AsyncMock()
    b.get_custom_emoji_stickers = AsyncMock(return_value=[])
    b.get_sticker_set = AsyncMock()
    b.set_my_commands = AsyncMock()
    return b


class FakeRedis:
    def __init__(self):
        self.h, self.kv = {}, {}
    async def hgetall(self, k): return dict(self.h)
    async def hset(self, k, f, v): self.h[f] = v
    async def hdel(self, k, f): return 1 if self.h.pop(f, None) is not None else 0
    async def get(self, k): return self.kv.get(k)
    async def set(self, k, v, ex=None): self.kv[k] = v
    async def delete(self, k): self.kv.pop(k, None)


@pytest.fixture
def env():
    redis, kit = FakeRedis(), ek.EmojiKit()
    app = MagicMock()
    handlers = {}
    def add(h, group=0):
        if isinstance(h, CommandHandler):
            handlers[next(iter(h.commands))] = h.callback
        elif isinstance(h, MessageHandler):
            handlers["capture"] = h.callback
            assert group == -2
    app.add_handler.side_effect = add

    async def get_redis():
        return redis
    ek.register(app, is_admin=lambda u: u == ADMIN, get_redis=get_redis, kit=kit)
    return SimpleNamespace(redis=redis, kit=kit, h=handlers, bot=_bot())


def _upd(msg):
    return SimpleNamespace(message=msg, effective_user=msg.from_user, effective_chat=msg.chat)


def _ctx(bot, args=()):
    return SimpleNamespace(bot=bot, args=list(args))


def _texts(bot):
    return [c.kwargs["text"] for c in bot.send_message.await_args_list]


# ── разбор ────────────────────────────────────────────────────────────────────
def test_extract_utf16_and_dedup():
    m = _msg("/emoji_id", [("😀", "5368324170671202286"), ("👍", "42"), ("😀", "5368324170671202286")])
    assert ek.extract_custom_emojis(m) == [("😀", "5368324170671202286"), ("👍", "42")]


def test_extract_sticker_and_none():
    st = Sticker("f", "u", 100, 100, False, False, Sticker.CUSTOM_EMOJI,
                 emoji="🔥", custom_emoji_id="77")
    assert ek.extract_custom_emojis(_msg("", sticker=st)) == [("🔥", "77")]
    assert ek.extract_custom_emojis(_msg("просто 😀 текст")) == []
    assert ek.extract_custom_emojis(None) == []


@pytest.mark.parametrize("arg,name", [
    ("https://t.me/addemoji/RestrictedEmoji", "RestrictedEmoji"),
    ("t.me/addstickers/Pack_1/", "Pack_1"),
    ("MyPack", "MyPack"),
    ("", None),
])
def test_parse_pack_name(arg, name):
    assert ek.parse_pack_name(arg) == name


def test_chunk_lines():
    parts = ek.chunk_lines(["x" * 10] * 100, limit=55)
    assert all(len(p) <= 55 for p in parts) and sum(p.count("x" * 10) for p in parts) == 100


# ── словарь ───────────────────────────────────────────────────────────────────
def test_kit_env_base_redis_override(monkeypatch):
    asyncio.run(_test_kit_env_base_redis_override(monkeypatch))


async def _test_kit_env_base_redis_override(monkeypatch):
    monkeypatch.setenv("TG_EMOJI_MAP", json.dumps({"header": "1", "BAD SLOT": "2", "x": "nan"}))
    kit = ek.EmojiKit.from_env()
    assert kit.export() == {"header": "1"}
    r = FakeRedis()
    await kit.set(r, "header", "9", "🐒")
    kit2 = ek.EmojiKit.from_env()
    await kit2.load(r)
    assert kit2.id("header") == "9"
    assert kit2.tag("header", "🐒") == '<tg-emoji emoji-id="9">🐒</tg-emoji>'
    assert kit2.tag("nope", "<b>") == "&lt;b&gt;"
    assert kit2.button_icon("header") == {"icon_custom_emoji_id": "9"}
    assert kit2.button_icon("nope") == {}
    assert await kit2.delete(r, "header") and kit2.id("header") == "1"  # вернулся базовый


# ── команды ───────────────────────────────────────────────────────────────────
def test_non_admin_and_group_silent(env):
    asyncio.run(_test_non_admin_and_group_silent(env))


async def _test_non_admin_and_group_silent(env):
    for m in (_msg("/emoji_id", [("😀", "1")], uid=OTHER, bot=env.bot),
              _msg("/emoji_id", [("😀", "1")], chat_type="group", bot=env.bot)):
        await env.h["emoji_id"](_upd(m), _ctx(env.bot))
        await env.h["emoji"](_upd(m), _ctx(env.bot))
    env.bot.send_message.assert_not_awaited()


def test_emoji_id_inline_with_pack_name(env):
    asyncio.run(_test_emoji_id_inline_with_pack_name(env))


async def _test_emoji_id_inline_with_pack_name(env):
    env.bot.get_custom_emoji_stickers.return_value = [
        SimpleNamespace(custom_emoji_id="5", set_name="MonkeyPack")]
    m = _msg("/emoji_id", [("🐒", "5")], bot=env.bot)
    await env.h["emoji_id"](_upd(m), _ctx(env.bot))
    t = _texts(env.bot)[0]
    assert '<tg-emoji emoji-id="5">🐒</tg-emoji> <code>5</code> · MonkeyPack' in t


def test_emoji_id_from_reply(env):
    asyncio.run(_test_emoji_id_from_reply(env))


async def _test_emoji_id_from_reply(env):
    src = _msg("смотри", [("⭐", "8")])
    m = _msg("/emoji_id", reply=src, bot=env.bot)
    await env.h["emoji_id"](_upd(m), _ctx(env.bot))
    assert "<code>8</code>" in _texts(env.bot)[0]


def test_emoji_id_capture_flow(env):
    asyncio.run(_test_emoji_id_capture_flow(env))


async def _test_emoji_id_capture_flow(env):
    await env.h["emoji_id"](_upd(_msg("/emoji_id", bot=env.bot)), _ctx(env.bot))
    assert env.redis.kv  # ждём следующее сообщение
    # обычный текст без custom emoji: не уходит агенту, режим остаётся
    with pytest.raises(ApplicationHandlerStop):
        await env.h["capture"](_upd(_msg("привет 😀", bot=env.bot)), _ctx(env.bot))
    assert env.redis.kv
    # другая команда проходит дальше
    await env.h["capture"](_upd(_msg("/start", bot=env.bot)), _ctx(env.bot))
    with pytest.raises(ApplicationHandlerStop):
        await env.h["capture"](_upd(_msg("вот", [("🍌", "33")], bot=env.bot)), _ctx(env.bot))
    assert not env.redis.kv and "<code>33</code>" in _texts(env.bot)[-1]
    # режим выключен: сообщения идут дальше как обычно
    await env.h["capture"](_upd(_msg("вот", [("🍌", "33")], bot=env.bot)), _ctx(env.bot))


def test_capture_ignores_non_admin(env):
    asyncio.run(_test_capture_ignores_non_admin(env))


async def _test_capture_ignores_non_admin(env):
    env.redis.kv[ek._k_capture(OTHER)] = "1"
    await env.h["capture"](_upd(_msg("x", [("🍌", "1")], uid=OTHER, bot=env.bot)), _ctx(env.bot))
    env.bot.send_message.assert_not_awaited()


def test_emoji_set_del_and_export(env):
    asyncio.run(_test_emoji_set_del_and_export(env))


async def _test_emoji_set_del_and_export(env):
    m = _msg("/emoji_set model.gemini", [("✨", "123")], bot=env.bot)
    await env.h["emoji_set"](_upd(m), _ctx(env.bot, ["model.gemini"]))
    assert env.kit.id("model.gemini") == "123"
    assert json.loads(env.redis.h["model.gemini"]) == {"id": "123", "fb": "✨"}
    bad = _msg("/emoji_set Плохой", [("✨", "1")], bot=env.bot)
    await env.h["emoji_set"](_upd(bad), _ctx(env.bot, ["Плохой"]))
    assert "Формат" in _texts(env.bot)[-1]

    await env.h["emoji_export"](_upd(_msg("/emoji_export", bot=env.bot)), _ctx(env.bot))
    kw = env.bot.send_document.await_args.kwargs
    assert 'TG_EMOJI_MAP={"model.gemini":"123"}' in kw["caption"]

    await env.h["emoji_del"](_upd(_msg("/emoji_del", bot=env.bot)), _ctx(env.bot, ["model.gemini"]))
    assert env.kit.id("model.gemini") is None and "удалён" in _texts(env.bot)[-1]


def test_emoji_pack(env):
    asyncio.run(_test_emoji_pack(env))


async def _test_emoji_pack(env):
    env.bot.get_sticker_set.return_value = SimpleNamespace(
        name="MonkeyPack", title="Monkeys",
        stickers=[SimpleNamespace(emoji="🐒", custom_emoji_id="1"),
                  SimpleNamespace(emoji="🍌", custom_emoji_id="2"),
                  SimpleNamespace(emoji="x", custom_emoji_id=None)])
    m = _msg("/emoji_pack https://t.me/addemoji/MonkeyPack", bot=env.bot)
    await env.h["emoji_pack"](_upd(m), _ctx(env.bot, ["https://t.me/addemoji/MonkeyPack"]))
    env.bot.get_sticker_set.assert_awaited_with("MonkeyPack")
    assert "2 шт." in _texts(env.bot)[0]
    doc = env.bot.send_document.await_args.kwargs
    data = json.loads(doc["document"].getvalue())
    assert data["emojis"] == [{"emoji": "🐒", "id": "1"}, {"emoji": "🍌", "id": "2"}]


def test_html_fallback_without_premium(env):
    asyncio.run(_test_html_fallback_without_premium(env))


async def _test_html_fallback_without_premium(env):
    env.bot.send_message.side_effect = [BadRequest("Custom emoji not allowed"), None]
    m = _msg("/emoji_id", [("🐒", "5")], bot=env.bot)
    await env.h["emoji_id"](_upd(m), _ctx(env.bot))
    assert "tg-emoji" not in _texts(env.bot)[1] and "<code>5</code>" in _texts(env.bot)[1]


def test_setup_scoped_commands(env):
    asyncio.run(_test_setup_scoped_commands(env))


async def _test_setup_scoped_commands(env):
    await ek.setup(env.bot, AsyncMock(return_value=env.redis), {ADMIN}, kit=env.kit)
    kw = env.bot.set_my_commands.await_args
    assert kw.kwargs["scope"].chat_id == ADMIN
    assert [c.command for c in kw.args[0]][:2] == ["start", "emoji"]
