"""Кнопки меню /start для Telegram: премиум-иконки из слотов, выделение выбранного,
раскладка в несколько кнопок в ряду и отправка с фолбэком без custom emoji.

Слоты заполняет админ командой /emoji_set (см. emoji_kit.py). Пустой слот —
обычный эмодзи или просто текст, поэтому меню работает и без Premium.

Выбранный пункт (модель, триггер, сессия):
  style="primary" (цвет, Premium не нужен) + галочка. Галочка — иконка из слота
  ui.check, если он задан (иконка у кнопки одна, поэтому она заменяет иконку
  модели), иначе текстовая «✓ » перед подписью.
"""
from __future__ import annotations

import logging
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest

try:  # прод: app/ в sys.path; тесты: pythonpath=app
    from emoji_kit import KIT, EmojiKit
except ImportError:  # pragma: no cover
    from app.emoji_kit import KIT, EmojiKit

log = logging.getLogger(__name__)

CHECK = "\u2713 "
_TG_EMOJI_RE = re.compile(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", re.S)


def btn(text: str, cb: str, *, slot: str | None = None, emoji: str = "",
        style: str | None = None, kit: EmojiKit = KIT) -> InlineKeyboardButton:
    """Кнопка с иконкой из слота. Если слот пуст, перед текстом ставится emoji."""
    kw = kit.button_icon(slot) if slot else {}
    label = f"{emoji} {text}" if (emoji and not kw) else text
    if style:
        kw["style"] = style
    return InlineKeyboardButton(label, callback_data=cb, **kw)


def choice(text: str, cb: str, selected: bool, *, slot: str | None = None,
           kit: EmojiKit = KIT) -> InlineKeyboardButton:
    """Пункт списка выбора: выбранный — primary + галочка (ui.check или «✓ »)."""
    if not selected:
        return btn(text, cb, slot=slot, kit=kit)
    if kit.id("ui.check"):
        return btn(text, cb, slot="ui.check", style="primary", kit=kit)
    return btn(CHECK + text, cb, slot=slot, style="primary", kit=kit)


def back(cb: str = "tg:menu:root", text: str = "Назад",
         kit: EmojiKit = KIT) -> InlineKeyboardButton:
    """«‹ Назад» или иконка ui.back + «Назад»."""
    if kit.id("ui.back"):
        return btn(text, cb, slot="ui.back", kit=kit)
    return InlineKeyboardButton("\u2039 " + text, callback_data=cb)


def grid(buttons: list[InlineKeyboardButton], cols: int = 2) -> list[list[InlineKeyboardButton]]:
    """Раскладка по cols кнопок в ряд (Telegram допускает до 8 в ряду)."""
    return [buttons[i:i + cols] for i in range(0, len(buttons), cols)]


# ── отправка с фолбэком ───────────────────────────────────────────────────────
def has_premium(text: str | None, markup) -> bool:
    if text and "<tg-emoji" in text:
        return True
    if isinstance(markup, InlineKeyboardMarkup):
        return any(b.icon_custom_emoji_id for row in markup.inline_keyboard for b in row)
    return False


def strip_premium(text: str | None, markup):
    """Убирает custom emoji: в тексте остаётся обычный эмодзи, у кнопок — подпись."""
    if text:
        text = _TG_EMOJI_RE.sub(r"\1", text)
    if isinstance(markup, InlineKeyboardMarkup):
        rows = []
        for row in markup.inline_keyboard:
            new = []
            for b in row:
                d = b.to_dict()
                d.pop("icon_custom_emoji_id", None)
                new.append(InlineKeyboardButton.de_json(d, None))
            rows.append(new)
        markup = InlineKeyboardMarkup(rows)
    return text, markup


async def _with_fallback(call, text, kwargs, kit: EmojiKit):
    markup = kwargs.get("reply_markup")
    try:
        return await call(text, **kwargs)
    except BadRequest as e:
        if "not modified" in str(e).lower() or not has_premium(text, markup):
            raise
        log.warning("custom emoji rejected, plain emoji for a while: %s", e)
        kit.suspend()
        text, kwargs["reply_markup"] = strip_premium(text, markup)
        return await call(text, **kwargs)


async def edit_menu(query, text: str, kit: EmojiKit = KIT, **kwargs):
    """query.edit_message_text, но если Telegram отверг custom emoji, шлёт без них."""
    return await _with_fallback(query.edit_message_text, text, kwargs, kit)


async def reply_menu(message, text: str, kit: EmojiKit = KIT, **kwargs):
    return await _with_fallback(message.reply_text, text, kwargs, kit)


async def send_menu(bot, chat_id, text: str, kit: EmojiKit = KIT, **kwargs):
    async def call(t, **kw):
        return await bot.send_message(chat_id, t, **kw)
    return await _with_fallback(call, text, kwargs, kit)
