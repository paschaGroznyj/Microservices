"""Премиум-эмодзи (custom emoji) для Telegram-бота: сбор ID и словарь слотов.

Bot API 9.4: бот может слать custom emoji в личку/группы/супергруппы и ставить
icon_custom_emoji_id на кнопки, если у владельца бота есть Telegram Premium.

Админские команды (только личка, только tg_id из ADMINS_INFO):
  /emoji                     справка и текущий словарь
  /emoji_id [эмодзи]         ID эмодзи из этого сообщения, из reply,
                             или из следующего сообщения (ждём CAPTURE_TTL)
  /emoji_pack <имя|ссылка>   все эмодзи набора t.me/addemoji/<имя> + JSON-файл
  /emoji_set <слот> <эмодзи> сохранить слот (эмодзи в сообщении или в reply)
  /emoji_del <слот>          удалить слот
  /emoji_export              словарь в JSON (для TG_EMOJI_MAP в .env)

Словарь: базовый слой из env TG_EMOJI_MAP (JSON {slot: id}), поверх него Redis
hash tg:emoji:map. В памяти держим копию, чтобы меню собирались синхронно.
"""
from __future__ import annotations

import html
import io
import json
import logging
import os
import re
import time
from typing import Awaitable, Callable

from telegram import (
    BotCommand, BotCommandScopeChat, Message, MessageEntity, Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application, ApplicationHandlerStop, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

log = logging.getLogger(__name__)

K_MAP = "tg:emoji:map"
CAPTURE_TTL = 300
SLOT_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,39}$")
PACK_RE = re.compile(r"(?:t\.me/(?:addemoji|addstickers)/)?([A-Za-z0-9_]{1,64})/?$")
TEXT_LIMIT = 3800  # запас до 4096 на HTML-теги

# Подсказка, какие слоты понадобятся UI. Свободные имена тоже разрешены.
SUGGESTED_SLOTS = (
    "header", "model.coder", "model.designer", "model.universal",
    "model.gemini", "model.gigachat", "model.deepseek",
    "menu.name", "menu.model", "menu.tools", "menu.triggers", "menu.alarms",
    "menu.sessions", "menu.keys", "menu.startlog",
    "ui.check", "ui.back", "ui.close",
)
SUSPEND_S = 600  # Telegram отверг custom emoji: столько секунд шлём без них

ADMIN_COMMANDS = [
    BotCommand("start", "Запустить бота"),
    BotCommand("emoji", "Премиум-эмодзи: справка и словарь"),
    BotCommand("emoji_id", "ID custom emoji из сообщения"),
    BotCommand("emoji_pack", "Все эмодзи набора"),
    BotCommand("emoji_set", "Сохранить эмодзи в слот"),
    BotCommand("emoji_del", "Удалить слот"),
    BotCommand("emoji_export", "Словарь в JSON"),
]


def _k_capture(uid: int) -> str:
    return f"tg:emoji:capture:{uid}"


# ── разбор сообщений ──────────────────────────────────────────────────────────
def extract_custom_emojis(msg: Message | None) -> list[tuple[str, str]]:
    """[(символ, custom_emoji_id)] из text/caption entities и custom-emoji стикера.
    Порядок как в сообщении, без повторов."""
    if msg is None:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(ch: str | None, eid: str | None):
        if eid and eid not in seen:
            seen.add(eid)
            out.append((ch or "❓", eid))

    if msg.text and msg.entities:
        for e in msg.entities:
            if e.type == MessageEntity.CUSTOM_EMOJI:
                add(msg.parse_entity(e), e.custom_emoji_id)
    if msg.caption and msg.caption_entities:
        for e in msg.caption_entities:
            if e.type == MessageEntity.CUSTOM_EMOJI:
                add(msg.parse_caption_entity(e), e.custom_emoji_id)
    st = msg.sticker
    if st is not None and getattr(st, "custom_emoji_id", None):
        add(st.emoji, st.custom_emoji_id)
    return out


def parse_pack_name(arg: str) -> str | None:
    m = PACK_RE.search((arg or "").strip())
    return m.group(1) if m else None


def tg_emoji(eid: str, fallback: str) -> str:
    return f'<tg-emoji emoji-id="{html.escape(eid)}">{html.escape(fallback)}</tg-emoji>'


def chunk_lines(lines: list[str], limit: int = TEXT_LIMIT) -> list[str]:
    parts, cur, size = [], [], 0
    for ln in lines:
        if cur and size + len(ln) + 1 > limit:
            parts.append("\n".join(cur))
            cur, size = [], 0
        cur.append(ln)
        size += len(ln) + 1
    if cur:
        parts.append("\n".join(cur))
    return parts


# ── словарь слотов ────────────────────────────────────────────────────────────
class EmojiKit:
    def __init__(self, base: dict[str, str] | None = None):
        self.base = dict(base or {})
        self.map: dict[str, dict] = {s: {"id": i, "fb": ""} for s, i in self.base.items()}
        self.suspended_until = 0.0

    def suspend(self, seconds: float = SUSPEND_S) -> None:
        """Telegram отверг custom emoji (Premium владельца кончился и т.п.):
        на время отдаём обычные эмодзи, чтобы меню не ломались."""
        self.suspended_until = time.monotonic() + seconds

    @property
    def active(self) -> bool:
        return bool(self.map) and time.monotonic() >= self.suspended_until

    @classmethod
    def from_env(cls) -> "EmojiKit":
        raw = os.environ.get("TG_EMOJI_MAP", "")
        base: dict[str, str] = {}
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    base = {str(k): str(v) for k, v in data.items()
                            if SLOT_RE.match(str(k)) and str(v).isdigit()}
            except ValueError:
                log.warning("TG_EMOJI_MAP: не JSON, игнорирую")
        return cls(base)

    async def load(self, r) -> None:
        try:
            raw = await r.hgetall(K_MAP) or {}
        except Exception as e:  # Redis лёг: остаёмся на базе из env
            log.warning("emoji map load failed: %s", e)
            return
        for slot, val in raw.items():
            try:
                d = json.loads(val)
                if isinstance(d, dict) and d.get("id"):
                    self.map[slot] = {"id": str(d["id"]), "fb": d.get("fb", "")}
            except ValueError:
                continue

    async def set(self, r, slot: str, eid: str, fallback: str) -> None:
        val = {"id": eid, "fb": fallback}
        await r.hset(K_MAP, slot, json.dumps(val, ensure_ascii=False))
        self.map[slot] = val

    async def delete(self, r, slot: str) -> bool:
        n = await r.hdel(K_MAP, slot)
        existed = slot in self.map
        if slot in self.base:
            self.map[slot] = {"id": self.base[slot], "fb": ""}
        else:
            self.map.pop(slot, None)
        return bool(n) or existed

    def id(self, slot: str) -> str | None:
        if time.monotonic() < self.suspended_until:
            return None
        v = self.map.get(slot)
        return v["id"] if v else None

    def tag(self, slot: str, fallback: str = "") -> str:
        """HTML для текста: custom emoji, если слот задан, иначе fallback (может быть "").
        Внутри tg-emoji Telegram требует обычный эмодзи: берём fallback, сохранённый
        при /emoji_set символ или ⭐."""
        eid = self.id(slot)
        if not eid:
            return html.escape(fallback)
        return tg_emoji(eid, fallback or self.map[slot].get("fb") or "\u2b50")

    def button_icon(self, slot: str) -> dict:
        """kwargs для InlineKeyboardButton: {'icon_custom_emoji_id': ...} или {}."""
        eid = self.id(slot)
        return {"icon_custom_emoji_id": eid} if eid else {}

    def export(self) -> dict[str, str]:
        return {s: v["id"] for s, v in sorted(self.map.items())}


KIT = EmojiKit.from_env()


# ── отправка с фолбэком ───────────────────────────────────────────────────────
async def _reply_html(msg: Message, text: str, plain: str | None = None):
    """custom emoji не прошли (нет Premium у владельца и т.п.) — шлём без них."""
    try:
        return await msg.reply_text(text, parse_mode=ParseMode.HTML,
                                    disable_web_page_preview=True)
    except BadRequest as e:
        log.warning("emoji reply rejected: %s", e)
        fb = plain if plain is not None else re.sub(r"</?tg-emoji[^>]*>", "", text)
        return await msg.reply_text(fb, parse_mode=ParseMode.HTML,
                                    disable_web_page_preview=True)


async def _pack_names(bot, ids: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for i in range(0, len(ids), 200):
        try:
            for st in await bot.get_custom_emoji_stickers(ids[i:i + 200]):
                if st.custom_emoji_id:
                    out[st.custom_emoji_id] = st.set_name or ""
        except TelegramError as e:
            log.warning("get_custom_emoji_stickers: %s", e)
    return out


def _id_lines(items: list[tuple[str, str]], packs: dict[str, str]) -> list[str]:
    lines = []
    for ch, eid in items:
        pk = packs.get(eid)
        tail = f" · {html.escape(pk)}" if pk else ""
        lines.append(f"{tg_emoji(eid, ch)} <code>{eid}</code>{tail}")
    return lines


async def _send_ids(msg: Message, bot, items: list[tuple[str, str]]):
    packs = await _pack_names(bot, [e for _, e in items])
    lines = [f"<b>Custom emoji: {len(items)}</b>", ""] + _id_lines(items, packs)
    for part in chunk_lines(lines):
        await _reply_html(msg, part)


# ── обработчики ───────────────────────────────────────────────────────────────
def register(application: Application, *,
             is_admin: Callable[[int], bool],
             get_redis: Callable[[], Awaitable],
             kit: EmojiKit = KIT) -> None:
    """Подключает админские команды. Не-админам и вне лички команды молчат,
    чтобы не светить их существование."""

    def _ok(update: Update) -> bool:
        u, c = update.effective_user, update.effective_chat
        return bool(u and c and c.type == "private" and is_admin(u.id))

    async def cmd_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return
        cur = kit.map
        lines = [
            "<b>Премиум-эмодзи</b>",
            "",
            "/emoji_id 😀 — ID эмодзи из сообщения (или reply, или пришли следом)",
            "/emoji_pack имя_или_ссылка — весь набор + JSON",
            "/emoji_set слот 😀 — сохранить (можно reply на сообщение с эмодзи)",
            "/emoji_del слот — удалить",
            "/emoji_export — словарь в JSON для TG_EMOJI_MAP",
            "",
            "Слоты для UI: " + ", ".join(f"<code>{s}</code>" for s in SUGGESTED_SLOTS),
            "",
            f"<b>Словарь: {len(cur)}</b>",
        ]
        for slot, v in sorted(cur.items()):
            lines.append(f"{tg_emoji(v['id'], v.get('fb') or '❓')} <code>{slot}</code> "
                         f"<code>{v['id']}</code>")
        if not cur:
            lines.append("пусто")
        for part in chunk_lines(lines):
            await _reply_html(update.message, part)

    async def cmd_emoji_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return
        msg = update.message
        items = extract_custom_emojis(msg) or extract_custom_emojis(msg.reply_to_message)
        if items:
            await _send_ids(msg, context.bot, items)
            return
        r = await get_redis()
        await r.set(_k_capture(update.effective_user.id), "1", ex=CAPTURE_TTL)
        await msg.reply_text(f"Пришли сообщение с премиум-эмодзи (или эмодзи-стикер), "
                             f"жду {CAPTURE_TTL // 60} мин. Отмена: /emoji_id stop")

    async def on_capture(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Группа -2: перехватывает следующее сообщение после пустого /emoji_id,
        чтобы оно не ушло агенту."""
        if not _ok(update) or update.message is None:
            return
        r = await get_redis()
        key = _k_capture(update.effective_user.id)
        if not await r.get(key):
            return
        msg = update.message
        if (msg.text or "").strip().lower() in ("/emoji_id stop", "stop", "отмена"):
            await r.delete(key)
            await msg.reply_text("Ок, отменил.")
            raise ApplicationHandlerStop
        items = extract_custom_emojis(msg)
        if not items:
            if (msg.text or "").startswith("/"):
                return  # другая команда: не мешаем, режим ждёт дальше
            await msg.reply_text("Премиум-эмодзи не нашёл. Обычные эмодзи ID не имеют. "
                                 "Пришли ещё раз или /emoji_id stop.")
            raise ApplicationHandlerStop
        await r.delete(key)
        await _send_ids(msg, context.bot, items)
        raise ApplicationHandlerStop

    async def cmd_emoji_pack(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return
        msg = update.message
        name = parse_pack_name(" ".join(context.args or []))
        if not name:
            # набор можно не знать по имени: берём его из эмодзи в сообщении/reply
            items = extract_custom_emojis(msg) or extract_custom_emojis(msg.reply_to_message)
            if items:
                packs = await _pack_names(context.bot, [items[0][1]])
                name = packs.get(items[0][1]) or None
        if not name:
            await msg.reply_text("Формат: /emoji_pack имя_набора или ссылка t.me/addemoji/…\n"
                                 "Или отправь /emoji_pack вместе с эмодзи из набора.")
            return
        try:
            ss = await context.bot.get_sticker_set(name)
        except TelegramError as e:
            await msg.reply_text(f"Набор {name} не получил: {e}")
            return
        items = [(st.emoji or "❓", st.custom_emoji_id)
                 for st in ss.stickers if getattr(st, "custom_emoji_id", None)]
        if not items:
            await msg.reply_text(f"В наборе {name} нет custom emoji (это обычные стикеры).")
            return
        head = [f"<b>{html.escape(ss.title)}</b> · <code>{html.escape(ss.name)}</code> · "
                f"{len(items)} шт.", ""]
        lines = head + [f"{i:>3}. {tg_emoji(e, ch)} <code>{e}</code>"
                        for i, (ch, e) in enumerate(items, 1)]
        for part in chunk_lines(lines):
            await _reply_html(msg, part)
        data = json.dumps({"name": ss.name, "title": ss.title,
                           "emojis": [{"emoji": ch, "id": e} for ch, e in items]},
                          ensure_ascii=False, indent=1).encode()
        await msg.reply_document(io.BytesIO(data), filename=f"emoji_{ss.name}.json")

    async def cmd_emoji_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return
        msg = update.message
        slot = (context.args or [""])[0].strip().lower()
        if not SLOT_RE.match(slot):
            await msg.reply_text("Формат: /emoji_set слот 😀  (слот: латиница, цифры, . _ -, "
                                 "до 40 символов, например model.gemini)")
            return
        items = extract_custom_emojis(msg) or extract_custom_emojis(msg.reply_to_message)
        if not items:
            await msg.reply_text("В сообщении нет премиум-эмодзи. Добавь его после слота "
                                 "или ответь командой на сообщение с ним.")
            return
        ch, eid = items[0]
        await kit.set(await get_redis(), slot, eid, ch)
        note = f"\nВзял первое из {len(items)}." if len(items) > 1 else ""
        await _reply_html(msg, f"{tg_emoji(eid, ch)} → <code>{slot}</code> "
                               f"(<code>{eid}</code>){note}")

    async def cmd_emoji_del(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return
        slot = (context.args or [""])[0].strip().lower()
        if not slot:
            await update.message.reply_text("Формат: /emoji_del слот")
            return
        ok = await kit.delete(await get_redis(), slot)
        base = " (остался базовый из TG_EMOJI_MAP)" if slot in kit.base else ""
        await update.message.reply_text(f"{slot}: {'удалён' if ok else 'не было'}{base}")

    async def cmd_emoji_export(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return
        data = kit.export()
        compact = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        await update.message.reply_document(
            io.BytesIO(json.dumps(data, ensure_ascii=False, indent=1).encode()),
            filename="tg_emoji_map.json",
            caption="Для .env (переживёт чистку Redis):\nTG_EMOJI_MAP=" + compact[:900],
        )

    pm = filters.ChatType.PRIVATE
    application.add_handler(
        MessageHandler(pm & (filters.TEXT | filters.CAPTION | filters.Sticker.ALL), on_capture),
        group=-2)
    for name, fn in (("emoji", cmd_emoji), ("emoji_id", cmd_emoji_id),
                     ("emoji_pack", cmd_emoji_pack), ("emoji_set", cmd_emoji_set),
                     ("emoji_del", cmd_emoji_del), ("emoji_export", cmd_emoji_export)):
        application.add_handler(CommandHandler(name, fn, filters=pm))


async def setup(bot, get_redis, admin_ids, kit: EmojiKit = KIT) -> None:
    """На старте: подтянуть словарь из Redis и показать команды в меню только админам."""
    try:
        await kit.load(await get_redis())
    except Exception as e:
        log.warning("emoji kit load: %s", e)
    for uid in admin_ids:
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(uid))
        except TelegramError as e:  # админ ещё не открывал бота
            log.info("admin commands for %s: %s", uid, e)
