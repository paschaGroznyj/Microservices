"""Меню /start: иконки из слотов, выделение выбранного, раскладка, фолбэк без custom emoji."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from telegram import InlineKeyboardMarkup
from telegram.error import BadRequest

import emoji_kit
import menu_ui
from app import bot
from models_catalog import ModelItem

MODELS6 = [ModelItem("coder", "GPT", True), ModelItem("designer", "Claude", True),
           ModelItem("universal", "GLM", True), ModelItem("gemini", "Gemini", True),
           ModelItem("gigachat", "GigaChat", True), ModelItem("deepseek", "DeepSeek", False)]


@pytest.fixture
def kit(monkeypatch):
    k = emoji_kit.KIT
    monkeypatch.setattr(k, "map", {})
    monkeypatch.setattr(k, "suspended_until", 0.0)
    return k


@pytest.fixture
def models(monkeypatch):
    monkeypatch.setattr(bot.MODELS, "snapshot", lambda: list(MODELS6))
    monkeypatch.setattr(bot.MODELS, "label",
                        lambda t: {m.id: m.label for m in MODELS6}.get(t or "coder", t))


def rows(kb: InlineKeyboardMarkup):
    return [[b.to_dict() for b in r] for r in kb.inline_keyboard]


def test_model_menu_two_per_row_plain(kit, models):
    r = rows(bot._menu_model("designer"))
    assert [len(x) for x in r] == [2, 2, 2, 1]
    flat = [b for x in r for b in x]
    sel = [b for b in flat if b.get("style")]
    assert [b["text"] for b in sel] == ["\u2713 Claude"]
    assert sel[0]["style"] == "primary"
    assert "DeepSeek \u00b7 недоступна" in [b["text"] for b in flat]
    assert r[-1][0] == {"text": "\u2039 Назад", "callback_data": "tg:menu:root"}
    assert not any("icon_custom_emoji_id" in b for b in flat)


def test_model_menu_icons_from_slots(kit, models):
    kit.map.update({"model.coder": {"id": "111", "fb": "🤖"},
                    "model.designer": {"id": "222", "fb": "🎨"}})
    flat = [b for x in rows(bot._menu_model("designer")) for b in x]
    by = {b["callback_data"]: b for b in flat}
    assert by["tg:set:model:coder"]["icon_custom_emoji_id"] == "111"
    # выбранная: иконка модели + текстовая галочка, цвет primary
    assert by["tg:set:model:designer"] == {"text": "\u2713 Claude", "callback_data": "tg:set:model:designer",
                                            "icon_custom_emoji_id": "222", "style": "primary"}
    assert "icon_custom_emoji_id" not in by["tg:set:model:gemini"]


def test_ui_check_slot_replaces_text_mark(kit, models):
    kit.map.update({"model.designer": {"id": "222", "fb": "🎨"},
                    "ui.check": {"id": "999", "fb": "✅"},
                    "ui.back": {"id": "555", "fb": "◀️"}})
    r = rows(bot._menu_model("designer"))
    by = {b["callback_data"]: b for x in r for b in x}
    assert by["tg:set:model:designer"] == {"text": "Claude", "callback_data": "tg:set:model:designer",
                                            "icon_custom_emoji_id": "999", "style": "primary"}
    assert r[-1][0] == {"text": "Назад", "callback_data": "tg:menu:root", "icon_custom_emoji_id": "555"}


def test_root_menu_pairs_and_emoji_fallback(kit):
    r = rows(bot._menu_root({}, is_admin=True))
    assert [[b["text"] for b in x] for x in r] == [
        ["Модель", "Инструменты"], ["Триггер", "Имя агента"],
        ["\U0001f4ac Сессии", "\U0001f511 Ключи API"], ["Будильники"],
        ["\U0001f512 Кто жал /start"], ["Закрыть"]]
    kit.map["menu.sessions"] = {"id": "333", "fb": "💬"}
    b = rows(bot._menu_root({}))[2][0]
    assert b == {"text": "Сессии", "callback_data": "tg:sess:list:0", "icon_custom_emoji_id": "333"}


def test_trigger_menu_one_row(kit):
    r = rows(bot._menu_trigger("mention"))
    assert [[b["text"] for b in x] for x in r] == [["\u2713 mention", "orchestrator"], ["\u2039 Назад"]]
    assert r[0][0]["style"] == "primary" and "style" not in r[0][1]


def test_tools_menu_two_per_row(kit):
    r = rows(bot._menu_tools(["internet"], is_admin=True))
    assert all(len(x) <= 2 for x in r) and r[-1][0]["callback_data"] == "tg:menu:root"
    assert sum(len(x) for x in r[:-1]) == len(bot.TG_TOOL_CATEGORIES) + len(bot.TG_ADMIN_TOOL_CATEGORIES)


def test_summary_header_and_model_tag(kit, models):
    plain = bot._settings_summary({"agent_model": "designer"})
    assert "<tg-emoji" not in plain and "Модель: <code>Claude</code>" in plain
    kit.map.update({"header": {"id": "1", "fb": "🐒"}, "model.designer": {"id": "222", "fb": ""}})
    txt = bot._settings_summary({"agent_model": "designer"})
    assert txt.startswith('<tg-emoji emoji-id="1">🐒</tg-emoji> <b>')
    assert 'Модель: <tg-emoji emoji-id="222">\u2b50</tg-emoji> <code>Claude</code>' in txt


def test_edit_menu_falls_back_and_suspends(kit, models):
    kit.map.update({"header": {"id": "1", "fb": "🐒"}, "model.coder": {"id": "111", "fb": "🤖"}})
    calls = []

    async def edit(text, **kw):
        calls.append((text, kw["reply_markup"]))
        if len(calls) == 1:
            raise BadRequest("Can't use custom emoji")
    q = type("Q", (), {"edit_message_text": staticmethod(edit)})()
    asyncio.run(menu_ui.edit_menu(q, bot._settings_summary({}), parse_mode="HTML",
                                  reply_markup=bot._menu_model("coder")))
    text2, kb2 = calls[1]
    assert "<tg-emoji" not in text2 and text2.startswith("🐒 <b>")
    assert not any(b.icon_custom_emoji_id for r in kb2.inline_keyboard for b in r)
    assert kb2.inline_keyboard[0][0].style == "primary"  # цвет остаётся
    assert not kit.active and kit.id("header") is None  # до конца паузы — обычные эмодзи


def test_edit_menu_not_modified_is_raised_without_retry(kit):
    kit.map["header"] = {"id": "1", "fb": "🐒"}
    edit = AsyncMock(side_effect=BadRequest("Message is not modified"))
    q = type("Q", (), {"edit_message_text": edit})()
    with pytest.raises(BadRequest):
        asyncio.run(menu_ui.edit_menu(q, bot._settings_summary({}), reply_markup=None))
    assert edit.await_count == 1 and kit.active


def test_plain_errors_propagate(kit):
    edit = AsyncMock(side_effect=BadRequest("chat not found"))
    q = type("Q", (), {"edit_message_text": edit})()
    with pytest.raises(BadRequest):
        asyncio.run(menu_ui.edit_menu(q, "x", reply_markup=None))
    assert edit.await_count == 1
