"""
max_service — интеграция бота мессенджера MAX в AuGent (аналог telegram_service).

Ядро (Коммит 1):
  • long-polling GET /updates (marker-based) — собственный цикл на MaxClient;
  • приём message_created → dispatch_to_agent (gateway_target="max")
    → POST chats_service /send_message → Kafka → agent;
  • обратный путь: agent → endpoint_consumer → POST /push_message (этот сервис)
    → MaxClient.send_message;
  • allow-list чатов через chats_service (/max/* — аналог /tg/*, Redis-кэш);
  • FastAPI push-API + /health.

ENV:
  MAX_TOKEN_API       — токен бота (business.max.ru / @MasterBot)
  CHATS_SERVICE_URL   — http://127.0.0.1:8001 (send_message + /max/*)
  AGENT_SERVICE_URL   — http://127.0.0.1:9001
  REDIS_URL           — redis://127.0.0.1:6379/0
  MAX_PUSH_PORT       — порт push-API (default 8011)
  CATCHPM_URL         — ссылка для гейта регистрации
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
os.environ["OPENBLAS_NUM_THREADS"] = "1"

import time
import uuid
import re
import random
from datetime import datetime, timezone
try:
    from zoneinfo import ZoneInfo
    MAX_TZ = ZoneInfo("Europe/Moscow")
except Exception:
    MAX_TZ = None

import httpx
import redis.asyncio as aioredis
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.api.max_client import MaxClient, MaxApiError
from app.media import (
    collect_message_items, upload_items_to_agent, AlbumBuffer,
    resolve_reply_body, with_reply_text, merge_items,
)
from app import apikeys_ui
from app.menu import (
    settings_summary, menu_root, menu_model, menu_tools, menu_trigger,
    menu_alarms, menu_alarm_detail, menu_sessions, menu_keys,
    MODELS, MAX_TRIGGERS, MAX_TOOL_CATEGORIES, MAX_ADMIN_TOOL_CATEGORIES,
    MAX_ALARM_PRESETS, MAX_ALARM_TITLES, _btn, keyboard,
)

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("max_bot")

MAX_TOKEN_API    = os.getenv("MAX_TOKEN_API", "")
CHATS_SERVICE_URL = os.getenv("CHATS_SERVICE_URL", "http://127.0.0.1:8001")
AGENT_SERVICE_URL = os.getenv("AGENT_SERVICE_URL", "http://127.0.0.1:9001")
REDIS_URL        = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
MAX_PUSH_PORT    = int(os.getenv("MAX_PUSH_PORT", "8011"))
CATCHPM_URL      = os.getenv("CATCHPM_URL", "https://catchpm.uva-advanced.ru")
POLL_TIMEOUT     = int(os.getenv("MAX_POLL_TIMEOUT", "30"))
ALLOWED_TTL      = int(os.getenv("MAX_ALLOWED_TTL", "60"))

# ── Оркестратор / буфер реплик (как в telegram_service) ──
ORCH_THROTTLE_SEC = float(os.getenv("ORCH_THROTTLE_SEC", "6"))
BUF_MAXLEN        = int(os.getenv("BUF_MAXLEN", "40"))
BUF_TTL           = int(os.getenv("BUF_TTL", "3600"))
AGENT_BUF_CLIP    = int(os.getenv("AGENT_BUF_CLIP", "400"))

# Типы апдейтов, которые слушаем на этапе ядра.
UPDATE_TYPES = ["message_created", "bot_added", "bot_started", "message_callback"]

# mid последней плашки "Думаю..." по chat_id — чтобы ответ агента отредактировал её.
_thinking_messages: dict[int, str] = {}


def _extract_mid(resp: dict) -> str | None:
    """mid из ответа POST /messages: {"message":{"body":{"mid":...}}}."""
    try:
        return (resp or {}).get("message", {}).get("body", {}).get("mid")
    except Exception:
        return None


async def _send_thinking(chat_id: int) -> None:
    """Плашка «Думаю...» сразу после входящего сообщения. mid запоминаем,
    первый текстовый чанк ответа агента снимет её через edit_message."""
    if client is None:
        return
    try:
        resp = await client.send_message(text="Думаю...", chat_id=chat_id, fmt=None)
        mid = _extract_mid(resp)
        if mid:
            _thinking_messages[chat_id] = mid
    except Exception as e:
        log.warning(f"thinking send fail chat={chat_id}: {e}")


def _parse_max_admin_ids() -> set:
    """user_id админов в MAX из ADMINS_INFO (поле max_id). Аналог _parse_tg_admin_ids."""
    raw = os.environ.get("ADMINS_INFO")
    logging.info(raw)
    ids = set()
    if not raw:
        return ids
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return ids
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return ids
    for item in data:
        if not isinstance(item, dict):
            continue
        mx = item.get("max_id")
        if mx is None:
            continue
        try:
            ids.add(int(mx))
        except (ValueError, TypeError):
            continue
    return ids


MAX_ADMIN_IDS = _parse_max_admin_ids()
logging.info(f"[admins_info] {MAX_ADMIN_IDS}")

def _is_max_admin(uid) -> bool:
    try:
        return int(uid) in MAX_ADMIN_IDS
    except (ValueError, TypeError):
        return False

client: MaxClient | None = None
_album = AlbumBuffer()
_redis: aioredis.Redis | None = None
_poll_task: asyncio.Task | None = None
# Инфо о самом боте (из get_me) — для распознавания обращения в группах.
_bot_id: int | None = None
_bot_name: str | None = None
_bot_username: str | None = None

api = FastAPI(title="MAX Bot Push API", telemetry={"logs": False})


# ══════════════════════════════════════════════════════════════
# Redis + allow-list
# ══════════════════════════════════════════════════════════════
async def get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis


def _k_allowed() -> str:
    return "max:allowed_chats"


async def _fetch_allowed_from_chats() -> list[str] | None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{CHATS_SERVICE_URL}/max/allowed_chats")
            if r.status_code == 200:
                return [str(x) for x in r.json().get("chats", [])]
    except Exception as e:
        log.warning(f"fetch allowed fail: {e}")
    return None


async def is_allowed(chat_id: int) -> bool:
    r = await get_redis()
    key = _k_allowed()
    cached = await r.smembers(key)
    if not cached:
        chats = await _fetch_allowed_from_chats()
        if chats is None:
            # fail-open на этапе ядра: если chats_service недоступен — не блокируем.
            return True
        if chats:
            await r.sadd(key, *chats)
            await r.expire(key, ALLOWED_TTL)
        cached = set(chats)
    return str(chat_id) in cached


async def get_chat_settings(chat_id: int) -> dict:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{CHATS_SERVICE_URL}/max/settings/{chat_id}")
            if r.status_code == 200:
                return r.json()
    except Exception as e:
        log.warning(f"get_chat_settings fail: {e}")
    return {}


async def save_chat_settings(chat_id: int, patch: dict) -> bool:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{CHATS_SERVICE_URL}/max/settings/{chat_id}", json=patch)
            r.raise_for_status()
        return True
    except Exception as e:
        log.error(f"save_chat_settings fail chat={chat_id}: {e}")
        return False



# ══════════════════════════════════════════════════════════════
# Триггеры и Будильники
# ══════════════════════════════════════════════════════════════
def _k_alarmedit(max_chat_id: int, uid: int) -> str: return f"max:alarmedit:{max_chat_id}:{uid}"
# ждём сообщение с ключом API после «Добавить/Заменить» в разделе «Ключи API»
def _k_apikey(max_chat_id: int, uid) -> str: return f"max:apikey:{max_chat_id}:{uid}"
def _k_trig(tid: int, stamp: str) -> str: return f"max:trig:{tid}:{stamp}"

async def fetch_chat_triggers(chat_id: int) -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            resp = await c.get(f"{CHATS_SERVICE_URL}/max/triggers/{chat_id}")
            resp.raise_for_status()
            return resp.json().get("triggers", []) or []
    except Exception as e:
        log.error(f"fetch_chat_triggers fail chat={chat_id}: {e}")
        return []

def _find_alarm_trigger(triggers: list[dict], preset_key: str) -> dict | None:
    for t in triggers or []:
        if t.get("preset_key") == preset_key:
            return t
    return None

async def ensure_alarm_trigger(chat_id: int, uid: int, preset_key: str) -> dict | None:
    triggers = await fetch_chat_triggers(chat_id)
    hit = _find_alarm_trigger(triggers, preset_key)
    if hit:
        return hit
    from app.menu import MAX_ALARM_TITLES, MAX_ALARM_PRESETS
    title = MAX_ALARM_TITLES.get(preset_key, preset_key)
    default_time = next((tm for k, _, tm in MAX_ALARM_PRESETS if k == preset_key), "09:00")
    body = {
        "kind": "recurring",
        "title": title,
        "time_msk": default_time,
        "days_of_week": [],
        "prompt": None,
        "preset_key": preset_key,
        "addressed": False,
        "added_by_user_id": uid,
        "added_by_source": "max",
    }
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            resp = await c.post(f"{CHATS_SERVICE_URL}/max/triggers/{chat_id}", json=body)
            resp.raise_for_status()
            return resp.json().get("trigger")
    except Exception as e:
        log.error(f"ensure_alarm_trigger fail chat={chat_id} preset={preset_key}: {e}")
        return None

async def patch_trigger(chat_id: int, trigger_id: int, patch: dict,
                        by: int | None = None) -> dict | None:
    """by — max id автора правки промпта (от него права автотриггера)."""
    if by and "prompt" in patch:
        patch = {**patch, "added_by_user_id": int(by), "added_by_source": "max"}
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            resp = await c.patch(f"{CHATS_SERVICE_URL}/max/triggers/{chat_id}/{trigger_id}", json=patch)
            resp.raise_for_status()
            return resp.json().get("trigger")
    except Exception as e:
        log.error(f"patch_trigger fail chat={chat_id} trigger={trigger_id}: {e}")
        return None

async def fetch_due_triggers(now_utc: datetime) -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            resp = await c.get(
                f"{CHATS_SERVICE_URL}/max/triggers_due",
                params={"utc_ts": now_utc.astimezone(timezone.utc).isoformat()}
            )
            resp.raise_for_status()
            return resp.json().get("triggers", []) or []
    except Exception as e:
        log.warning(f"fetch_due_triggers fail: {e}")
        return []

async def mark_trigger_fired_remote(chat_id: str, trigger_id: int) -> None:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            await c.post(f"{CHATS_SERVICE_URL}/max/triggers/{chat_id}/{trigger_id}/fired")
    except Exception as e:
        log.warning(f"mark_trigger_fired fail tid={trigger_id}: {e}")

async def run_trigger_scan():
    now_utc = datetime.now(timezone.utc)
    stamp = now_utc.strftime("%Y%m%d%H%M")
    triggers = await fetch_due_triggers(now_utc)
    if not triggers:
        return
    r = await get_redis()
    log.info(f"[scheduler] max-trigger-scan utc={now_utc.isoformat()} due={len(triggers)}")
    for t in triggers:
        tid = t["id"]
        cid = t["chat_id"]
        try:
            fire_stamp = t.get("fire_stamp") or stamp
            fresh = await r.set(_k_trig(tid, fire_stamp), "1", nx=True, ex=180)
            if not fresh:
                continue
            addressed = bool(t.get("addressed"))
            slot = t.get("preset_key") or t.get("kind") or "custom"
            custom_prompt = t.get("prompt")
            
            # Для проактивной инициации в MAX: собираем payload и отправляем в chats_service
            settings = await get_chat_settings(int(cid))
            session_id = await ensure_session(int(cid), 0)
            payload = {
                "user_id": 0,
                "username": "чат",
                "chat_id": str(session_id),
                "max_chat_id": str(cid),
                "message": "",
                "type_query": "agent",
                "gateway_target": "max",
                "request_id": str(uuid.uuid4()),
                "message_id": str(uuid.uuid4()),
                "selected_tools": settings.get("selected_tools") or [],
                "agent_model": settings.get("agent_model"),
                "context_size": "medium",
                "has_files": False,
                "is_from_bot": False,
                "tb_name": None,
                "initiated": True,
                "slot": slot,
                "addressed": addressed,
                "target_username": None,
                "sad_followup": False,
                "custom_prompt": custom_prompt,
                # chats_service по нему берёт автора из БД (права автотриггера)
                "trigger_id": tid,
            }
            async with httpx.AsyncClient(timeout=15) as client:
                await client.post(f"{CHATS_SERVICE_URL}/send_message", json=payload)
            await mark_trigger_fired_remote(cid, tid)
        except Exception as e:
            log.warning(f"max-trigger-scan fire fail tid={tid} chat={cid}: {e}")

def build_scheduler():
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.interval import IntervalTrigger
    sched = AsyncIOScheduler(timezone=MAX_TZ)
    sched.add_job(run_trigger_scan,
                  IntervalTrigger(minutes=1, timezone=MAX_TZ),
                  id="max-trigger-scan", misfire_grace_time=45, max_instances=1,
                  coalesce=True)
    return sched

# ══════════════════════════════════════════════════════════════
# Оркестрация: буфер реплик в Redis + lite-LLM-фильтр (как в TG)
# ══════════════════════════════════════════════════════════════
def _k_buf(chat_id: int) -> str:      return f"max:buf:{chat_id}"
def _k_buf_mark(chat_id: int) -> str: return f"max:buf_mark:{chat_id}"
def _k_orch_ts(chat_id: int) -> str:  return f"max:orch_ts:{chat_id}"


async def buffer_push(chat_id: int, author: str, text: str) -> None:
    """Добавляет реплику в буфер (rpush + ltrim + TTL)."""
    r = await get_redis()
    line = f"{author}: {text}".replace("\n", " ").strip()
    if not line:
        return
    try:
        pipe = r.pipeline()
        pipe.rpush(_k_buf(chat_id), line)
        pipe.ltrim(_k_buf(chat_id), -BUF_MAXLEN, -1)
        pipe.expire(_k_buf(chat_id), BUF_TTL)
        await pipe.execute()
    except Exception as e:
        log.warning(f"buffer_push fail chat={chat_id}: {e}")


async def buffer_lines(chat_id: int) -> list[str]:
    """Скользящее окно последних реплик (для оркестратора)."""
    r = await get_redis()
    try:
        return await r.lrange(_k_buf(chat_id), 0, -1)
    except Exception as e:
        log.warning(f"buffer_lines fail chat={chat_id}: {e}")
        return []


async def buffer_push_agent(chat_id: int, agent_name: str | None, text: str) -> None:
    """Кладёт ОТВЕТ агента в тот же буфер — чтобы оркестратор видел связь
    «это продолжение диалога с ботом». Обрезаем до AGENT_BUF_CLIP."""
    author = (agent_name or "").strip() or "Ассистент"
    body = (text or "").replace("\n", " ").strip()
    if not body:
        return
    if len(body) > AGENT_BUF_CLIP:
        body = body[:AGENT_BUF_CLIP].rstrip() + "…"
    await buffer_push(chat_id, author, body)


async def buffer_flush(chat_id: int) -> list[str]:
    """Берёт реплики ПОСЛЕ маркера (что ещё не отдавали агенту) и сдвигает
    маркер. Буфер НЕ удаляется — оркестратор держит скользящее окно."""
    r = await get_redis()
    try:
        async with r.pipeline(transaction=True) as pipe:
            pipe.lrange(_k_buf(chat_id), 0, -1)
            pipe.get(_k_buf_mark(chat_id))
            res = await pipe.execute()
        all_lines = res[0] or []
        try:
            mark = int(res[1]) if res[1] is not None else 0
        except (TypeError, ValueError):
            mark = 0
        total = len(all_lines)
        if mark > total:
            mark = 0
        fresh = all_lines[mark:]
        await r.set(_k_buf_mark(chat_id), str(total), ex=BUF_TTL)
        return fresh
    except Exception as e:
        log.warning(f"buffer_flush fail chat={chat_id}: {e}")
        return []


async def orchestrator_allowed(chat_id: int) -> bool:
    """Throttle: не дёргать оркестратор чаще ORCH_THROTTLE_SEC на чат."""
    r = await get_redis()
    try:
        ok = await r.set(_k_orch_ts(chat_id), "1", nx=True, ex=int(ORCH_THROTTLE_SEC))
        return bool(ok)
    except Exception as e:
        log.warning(f"orch throttle fail chat={chat_id}: {e}")
        return True


async def orchestrator_should_respond(chat_id: int, lines: list[str]) -> bool:
    """Спрашивает lite-LLM в agent_service — реагировать на буфер или нет.
    Переиспользуем общий эндпоинт /api/tg/should_respond (платформонезависим)."""
    if not lines:
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.post(
                f"{AGENT_SERVICE_URL}/api/tg/should_respond",
                json={"chat_id": str(chat_id), "buffer_lines": lines},
            )
            resp.raise_for_status()
            return bool(resp.json().get("respond", False))
    except Exception as e:
        log.warning(f"orchestrator call fail chat={chat_id}: {e}")
        return False  # fail в сторону молчания



# Лог участников: не чаще раза в MEMBER_SEEN_TTL на (чат, человек), если имя/@ не менялись.
MEMBER_SEEN_TTL = int(os.getenv("MEMBER_SEEN_TTL", "3600"))
_member_tasks: set = set()


def _spawn_member_log(coro) -> None:
    """Фоновая запись участника: не задерживает обработку апдейта."""
    t = asyncio.create_task(coro)
    _member_tasks.add(t)
    t.add_done_callback(_member_tasks.discard)


async def _member_seen_recently(prefix: str, chat_id, user_id, sig: str) -> bool:
    try:
        r = await get_redis()
        old = await r.get(f"{prefix}:member_seen:{chat_id}:{user_id}")
        if isinstance(old, bytes):
            old = old.decode()
        return old == sig
    except Exception:
        return False


async def _mark_member_seen(prefix: str, chat_id, user_id, sig: str) -> None:
    try:
        r = await get_redis()
        await r.set(f"{prefix}:member_seen:{chat_id}:{user_id}", sig, ex=MEMBER_SEEN_TTL)
    except Exception:
        pass


async def upsert_member(chat_id: int, user_id: int, username: str | None,
                        first_name: str | None, last_name: str | None = None,
                        is_bot: bool = False) -> None:
    """Лог участника → chats_service /max/members (max_chat_members)."""
    if not user_id:
        return
    sig = f"{username or ''}|{first_name or ''}|{last_name or ''}"
    if await _member_seen_recently("max", chat_id, user_id, sig):
        return
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            resp = await c.post(f"{CHATS_SERVICE_URL}/max/members", json={
                "chat_id": str(chat_id),
                "user_id": user_id,
                "username": username,
                "first_name": first_name,
                "last_name": last_name,
                "is_bot": bool(is_bot),
            })
        if resp.status_code >= 400:
            log.warning(f"upsert_member chat={chat_id} user={user_id}: HTTP {resp.status_code} {resp.text[:200]}")
            return
        await _mark_member_seen("max", chat_id, user_id, sig)
    except Exception as e:
        log.warning(f"upsert_member fail chat={chat_id} user={user_id}: {e}")


_MEMBER_UPDATE_TYPES = ("message_created", "message_edited", "message_callback",
                        "bot_started", "bot_added")


def _member_from_update(update: dict) -> tuple[int | None, dict]:
    """(chat_id, user) автора апдейта. У MAX @-тега нет: username почти всегда пуст."""
    utype = update.get("update_type") or update.get("type")
    if utype not in _MEMBER_UPDATE_TYPES:
        return None, {}
    msg = update.get("message") or {}
    chat_id = (msg.get("recipient") or {}).get("chat_id") or update.get("chat_id")
    if utype == "message_callback":
        user = (update.get("callback") or {}).get("user") or {}
    elif utype in ("message_created", "message_edited"):
        user = msg.get("sender") or {}
    else:
        user = update.get("user") or {}
    try:
        return (int(chat_id) if chat_id is not None else None), user
    except (TypeError, ValueError):
        return None, {}


def track_member(update: dict) -> None:
    """Лог автора любого апдейта до гейтов доступа (фоном)."""
    chat_id, u = _member_from_update(update)
    try:
        uid = int(u.get("user_id") or 0)
    except (TypeError, ValueError):
        uid = 0
    if chat_id is None or not uid:
        return
    first = (u.get("first_name") or "").strip() or (u.get("name") or "").strip() or None
    last = (u.get("last_name") or "").strip() or None
    username = (u.get("username") or "").strip().lstrip("@") or None
    _spawn_member_log(upsert_member(chat_id, uid, username, first,
                                    last_name=last, is_bot=bool(u.get("is_bot"))))


def _is_group(recipient: dict) -> bool:
    """MAX: recipient.chat_type ∈ dialog|chat|channel. Группа — не dialog."""
    ct = (recipient or {}).get("chat_type")
    if ct:
        return ct != "dialog"
    # Фолбэк, если chat_type не пришёл: в dialog chat_id == user_id собеседника.
    return True


def _mentions_bot(msg: dict, text: str) -> bool:
    """Прямое обращение к боту в группе: reply на сообщение бота ИЛИ
    текстовый тег по имени/username бота. markup во входящем MAX-теле нет,
    поэтому ловим reply (message.link.type==reply + sender==bot) и тег."""
    # 1) reply на бота
    link = msg.get("link") or {}
    if link.get("type") == "reply":
        linked = link.get("message")
        linked = linked if isinstance(linked, dict) else {}
        ls = link.get("sender") or linked.get("sender") or {}
        if _bot_id and ls.get("user_id") == _bot_id:
            return True
    # 2) тег по username / имени бота в тексте
    low = (text or "").lower()
    if _bot_username and f"@{_bot_username.lower()}" in low:
        return True
    if _bot_name:
        name = _bot_name.strip().lower()
        if name and name in low:
            return True
    return False


def _registration_gate_text(chat_id: int) -> str:
    return (
        "У вас нет доступа к агенту в этом чате.\n\n"
        f"Регистрация чатов — через интерфейс AuGent: {CATCHPM_URL}\n\n"
        f"Передайте администратору chat_id этого чата: {chat_id}"
    )


# ══════════════════════════════════════════════════════════════
# Проброс в агента
# ══════════════════════════════════════════════════════════════
# ════════════════════════════════════════════════════════════
# Сессии + имя агента (per-chat, Redis-реестр по аналогии с telegram_service)
# ════════════════════════════════════════════════════════════
# Физический max chat_id — адрес доставки; session_id (chat_id в chats_service)
# — ключ памяти/истории агента. Один чат → N сессий.
def _k_session(max_chat_id: int) -> str: return f"max:session:{max_chat_id}"
def _k_sessions_reg(max_chat_id: int) -> str: return f"max:sessions:{max_chat_id}"
def _k_setname(max_chat_id: int, uid) -> str: return f"max:setname:{max_chat_id}:{uid}"


def _session_id(chat_id, raw) -> str:
    """UUID сессии или физический ID этой же группы (история до появления сессий).

    Физический ID сам как fallback не подставляется — допустим только уже
    выбранный/сохранённый. Всё остальное — ValueError, без записи и dispatch.
    """
    from uuid import UUID
    raw = str(raw)
    try:
        return str(UUID(raw))
    except ValueError:
        if raw == str(chat_id):
            return raw
        raise ValueError(f"Invalid session id for chat {chat_id}")


async def get_current_session(max_chat_id: int) -> str | None:
    """Активный UUID из БД chats_service; сбои не маскируем отсутствием."""
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(f"{CHATS_SERVICE_URL}/max/session/{max_chat_id}")
        response.raise_for_status()
        sid = response.json()["session_id"]
        if sid is not None:
            sid = _session_id(max_chat_id, sid)
        return sid


async def set_current_session(max_chat_id: int, session_id) -> None:
    """Выбор меню сохраняется в PostgreSQL до отправки подтверждения."""
    sid = _session_id(max_chat_id, session_id)
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"{CHATS_SERVICE_URL}/max/session/{max_chat_id}",
            json={"session_id": sid},
        )
        response.raise_for_status()
        if response.json()["session_id"] != sid:
            raise RuntimeError("Session selection was not persisted")


async def create_session(user_id) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.post(f"{CHATS_SERVICE_URL}/chat/new", json={"user_id": user_id})
            resp.raise_for_status()
            return str(resp.json().get("chat_id"))
    except Exception as e:
        log.error(f"create_session fail user={user_id}: {e}")
        return None


async def register_session(max_chat_id: int, session_id, title: str = "") -> None:
    try:
        r = await get_redis()
        payload = json.dumps({"title": title or "", "ts": int(time.time())})
        await r.hset(_k_sessions_reg(max_chat_id), str(session_id), payload)
    except Exception as e:
        log.warning(f"register_session fail chat={max_chat_id}: {e}")


async def touch_session_title(max_chat_id: int, session_id, last_text: str) -> None:
    try:
        r = await get_redis()
        key = _k_sessions_reg(max_chat_id)
        raw = await r.hget(key, str(session_id))
        meta = json.loads(raw) if raw else {}
        if not meta.get("title"):
            t = " ".join((last_text or "").split())
            meta["title"] = t[:60] if t else ""
        meta["ts"] = int(time.time())
        await r.hset(key, str(session_id), json.dumps(meta))
    except Exception as e:
        log.warning(f"touch_session_title fail chat={max_chat_id}: {e}")


async def ensure_session(max_chat_id: int, user_id) -> str:
    """ID группы -> активная сессия (UUID или корневая история = ID группы).

    Источник истины — БД. Если поле NULL (миграция / первое обращение):
    старая Redis-привязка, если есть, иначе физический ID группы — та история,
    в которой группа жила до появления сессий. Новый UUID здесь не создаётся,
    только через меню. Атомарный only_if_unset сохраняет конкурентный выбор меню.
    Сбой БД/Redis или невалидная старая привязка — fail closed.
    """
    sid = await get_current_session(max_chat_id)
    if sid:
        return sid
    r = await get_redis()
    legacy = await r.get(_k_session(max_chat_id))
    payload = {"only_if_unset": True, "session_id": str(max_chat_id)}
    if legacy:
        try:
            payload["session_id"] = _session_id(max_chat_id, legacy)
        except ValueError as exc:
            raise RuntimeError("Invalid legacy session; select the original session in menu") from exc
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"{CHATS_SERVICE_URL}/max/session/{max_chat_id}", json=payload,
        )
        response.raise_for_status()
        sid = _session_id(max_chat_id, response.json()["session_id"])
    # Метаданные меню остаются кешем: потеря Redis не влияет на активный UUID.
    await register_session(max_chat_id, sid)
    return sid


async def list_sessions(max_chat_id: int) -> list:
    try:
        r = await get_redis()
        raw = await r.hgetall(_k_sessions_reg(max_chat_id))
        out = []
        for sid, meta_raw in (raw or {}).items():
            try:
                meta = json.loads(meta_raw)
            except Exception:
                meta = {}
            out.append({"id": sid, "title": meta.get("title") or "",
                        "ts": int(meta.get("ts") or 0)})
        out.sort(key=lambda x: x["ts"], reverse=True)
        return out
    except Exception as e:
        log.error(f"list_sessions fail chat={max_chat_id}: {e}")
        return []


async def _consume_alarmedit(max_chat_id: int, user_id, text: str) -> bool:
    """Перехват текстового ввода для настройки будильников (tz / time:<preset> / prompt:<preset>)."""
    if not user_id:
        return False
    try:
        r = await get_redis()
        key = _k_alarmedit(max_chat_id, int(user_id))
        alarm_flag = await r.get(key)
        if not alarm_flag:
            return False
        await r.delete(key)
    except Exception as e:
        log.warning(f"consume_alarmedit fail chat={max_chat_id}: {e}")
        return False

    value = (text or "").strip()
    reply_msg = None
    if alarm_flag == "tz":
        tz_ok = False
        try:
            if ZoneInfo is not None:
                ZoneInfo(value)
                tz_ok = True
        except Exception:
            tz_ok = False
        if not tz_ok:
            reply_msg = "Неизвестный часовой пояс. Пример: Europe/Moscow или Europe/Samara."
        else:
            ok = await save_chat_settings(max_chat_id, {"timezone_name": value})
            reply_msg = f"Timezone: {value}" if ok else "Ошибка сохранения."
    else:
        kind_flag, _, preset_key = str(alarm_flag).partition(":")
        if kind_flag == "time":
            if not re.match(r"^([01]?[0-9]|2[0-3]):[0-5][0-9]$", value):
                reply_msg = "Формат времени HH:MM (например 08:00)."
            else:
                hh, mm = value.split(":")
                norm = f"{int(hh):02d}:{mm}"
                trig = await ensure_alarm_trigger(max_chat_id, int(user_id), preset_key)
                ok = trig and await patch_trigger(max_chat_id, int(trig["id"]), {"time_msk": norm})
                reply_msg = f"{MAX_ALARM_TITLES.get(preset_key, preset_key)}: {norm}" if ok else "Ошибка сохранения."
        elif kind_flag == "prompt":
            new_prompt = value[:2000]
            trig = await ensure_alarm_trigger(max_chat_id, int(user_id), preset_key)
            ok = trig and await patch_trigger(max_chat_id, int(trig["id"]), {"prompt": new_prompt}, by=int(user_id))
            reply_msg = f"Промпт для {MAX_ALARM_TITLES.get(preset_key, preset_key)} сохранён." if ok else "Ошибка сохранения."

    if reply_msg and client is not None:
        try:
            await client.send_message(text=reply_msg, chat_id=max_chat_id, fmt=None)
        except Exception:
            pass
    return True


async def _consume_apikey(info: dict) -> bool:
    """Личка: если ждём ключ API — сохраняем его через chats_service и удаляем
    сообщение с ключом. Текст ключа не логируется и не уходит агенту.
    GETDEL — защита от дубля апдейта. True, если сообщение поглощено."""
    if info.get("is_group", True):
        return False
    chat_id, user_id = info["chat_id"], info.get("user_id")
    try:
        r = await get_redis()
        key = _k_apikey(chat_id, user_id)
        try:
            flag = await r.execute_command("GETDEL", key)
        except Exception:
            flag = await r.get(key)
            if flag:
                await r.delete(key)
    except Exception:
        return False
    if not flag:
        return False
    deleted = False
    if client is not None and info.get("message_id"):
        try:
            await client.delete_message(info["message_id"])
            deleted = True
        except Exception:
            deleted = False
    value = (info.get("text") or "").strip()
    provider = apikeys_ui.norm_provider(flag) or apikeys_ui.PROVIDER
    ok, err = (await apikeys_ui.save(CHATS_SERVICE_URL, chat_id, value, provider)) if value else (False, "Пустой ключ")
    log.info(f"[apikeys] set chat={chat_id} provider={provider} ok={ok} msg_deleted={deleted}")
    item, st_err = await apikeys_ui.fetch_status(CHATS_SERVICE_URL, chat_id)
    note = apikeys_ui.saved_note(provider, ok, err)
    if not deleted:
        note += "\n\nНе получилось удалить сообщение с ключом, удали его вручную."
    if client is not None:
        try:
            await client.send_message(text=apikeys_ui.keys_text(item, st_err) + "\n\n" + note,
                                      chat_id=chat_id, fmt="markdown",
                                      attachments=menu_keys(item, st_err))
        except Exception as e:
            log.warning(f"[apikeys] reply fail chat={chat_id}: {type(e).__name__}")
    return True


async def _consume_setname(max_chat_id: int, user_id, text: str) -> bool:
    """Если для чата/юзера висит флаг ожидания имени — сохраняем имя
    и гасим флаг. Возвращает True, если сообщение было поглощено."""
    try:
        r = await get_redis()
        key = _k_setname(max_chat_id, user_id)
        if not await r.get(key):
            return False
        await r.delete(key)
    except Exception as e:
        log.warning(f"consume_setname fail chat={max_chat_id}: {e}")
        return False
    raw = (text or "").strip()
    new_name = "" if raw == "-" else raw[:40]
    ok = await save_chat_settings(max_chat_id, {"agent_name": new_name})
    if client is not None:
        if not ok:
            msg = "Не удалось сохранить имя, попробуйте позже."
        elif new_name:
            msg = f"Имя агента: {new_name}"
        else:
            msg = "Имя сброшено к дефолту."
        try:
            await client.send_message(text=msg, chat_id=max_chat_id, fmt=None)
        except Exception:
            pass
    return True


async def dispatch_to_agent(chat_id: int, user_id: int, username: str, text: str,
                            items: list | None = None):
    """ChatMessage(gateway_target="max") в chats_service. Если есть вложения
    (items=[{file_b64,file_name,kind}]) — ПОСЛЕ постановки в очередь грузим
    файлы в agent_service /web/upload_files под тем же message_id (агент ждёт
    их через wait_for_files). Аналог telegram_service."""
    settings = await get_chat_settings(chat_id)
    logging.info(f"[settings] {settings}")
    items = merge_items(items or [])
    has_files = bool(items)
    message_id = str(uuid.uuid4())
    # chat_id здесь — ФИЗИЧЕСКИЙ max chat_id. Ключ памяти агента — активная сессия.
    session_id = await ensure_session(chat_id, user_id)
    await touch_session_title(chat_id, session_id, text)
    payload = {
        "user_id": user_id,
        "username": username or f"max_{user_id}",
        "chat_id": str(session_id),
        "max_chat_id": str(chat_id),
        "message": text or "",
        "type_query": "agent",
        "gateway_target": "max",
        "input_format": "text",
        "request_id": str(uuid.uuid4()),
        "message_id": message_id,
        "selected_tools": settings.get("selected_tools") or [],
        "agent_model": settings.get("agent_model"),
        "context_size": "medium",
        "has_files": has_files,
        "is_from_bot": False,
        "tb_name": None,
    }
    async with httpx.AsyncClient(timeout=15) as c:
        resp = await c.post(f"{CHATS_SERVICE_URL}/send_message", json=payload)
        resp.raise_for_status()
    log.info(f"dispatched to agent chat={chat_id} req={payload['request_id']} "
             f"files={len(items)}")
    # Файлы шлём после постановки: agent уже ждёт их по message_id.
    # Ключ media_store — chat_id, с которым зовём агента (payload.chat_id).
    if has_files:
        await upload_items_to_agent(AGENT_SERVICE_URL, message_id, session_id,
                                    user_id, items)


# ══════════════════════════════════════════════════════════════
# Обработка апдейтов MAX
# ══════════════════════════════════════════════════════════════
def _sender_name(sender: dict) -> str:
    """У MAX нет username — собираем из first_name+last_name, fallback name."""
    first = (sender.get("first_name") or "").strip()
    last = (sender.get("last_name") or "").strip()
    full = (first + " " + last).strip()
    return full or (sender.get("name") or "").strip()


def _extract_message(update: dict) -> dict | None:
    """Из message_created вытаскиваем chat_id/user_id/username/text.

    Структура MAX: update.message.{sender{user_id,name},recipient{chat_id},body{text}}.
    """
    msg = update.get("message") or {}
    recipient = msg.get("recipient") or {}
    sender = msg.get("sender") or {}
    body = msg.get("body") or {}
    chat_id = recipient.get("chat_id")
    text = body.get("text") or ""
    has_att = bool(body.get("attachments"))
    if chat_id is None or (not text and not has_att):
        return None
    is_group = _is_group(recipient)
    return {
        "chat_id": int(chat_id),
        "user_id": int(sender.get("user_id") or 0),
        "username": _sender_name(sender),
        "text": text,
        "message_id": body.get("mid") or msg.get("message_id"),
        "has_attachments": has_att,
        "is_group": is_group,
        # прямое обращение к боту (reply/тег) — считаем только в группе
        "is_mention": bool(is_group and _mentions_bot(msg, text)),
    }


async def _send_menu(chat_id: int, settings: dict, is_admin: bool = False) -> None:
    await client.send_message(
        text=settings_summary(settings), chat_id=chat_id, fmt="markdown",
        attachments=menu_root(is_admin=is_admin),
    )


async def cmd_start(chat_id: int, user_id: int | None = None) -> None:
    """Открыть меню настроек. Гейт регистрации — как в telegram_service."""
    if not await is_allowed(chat_id):
        await client.send_message(text=_registration_gate_text(chat_id),
                                  chat_id=chat_id, fmt=None)
        return
    settings = await get_chat_settings(chat_id)
    await _send_menu(chat_id, settings, is_admin=_is_max_admin(user_id))


async def handle_callback(update: dict) -> None:
    """Нажатие inline-кнопки меню (message_callback). per-chat, доступно всем."""
    cb = update.get("callback") or {}
    callback_id = cb.get("callback_id")
    data = cb.get("payload") or ""
    cb_user = cb.get("user") or {}
    user_id = cb_user.get("user_id")
    is_admin = _is_max_admin(user_id)
    msg = update.get("message") or {}
    recipient = msg.get("recipient") or {}
    body = msg.get("body") or {}
    chat_id = recipient.get("chat_id")
    message_id = body.get("mid")
    if chat_id is None or client is None:
        return
    chat_id = int(chat_id)

    async def ack(text: str | None = None):
        if callback_id:
            try:
                await client.answer_callback(callback_id, notification=text)
            except Exception as e:
                log.warning(f"answer_callback fail: {e}")

    async def rerender(attachments: list[dict], settings: dict | None = None):
        s = settings if settings is not None else await get_chat_settings(chat_id)
        if message_id:
            try:
                await client.edit_message(message_id, settings_summary(s),
                                          attachments=attachments, fmt="markdown")
                return
            except Exception as e:
                log.warning(f"edit_message fail: {e}")
        await client.send_message(text=settings_summary(s), chat_id=chat_id,
                                  fmt="markdown", attachments=attachments)

    if not await is_allowed(chat_id):
        await ack("Чат не зарегистрирован.")
        return

    if data == "max:close":
        await ack()
        if message_id:
            try:
                await client.edit_message(message_id, settings_summary(
                    await get_chat_settings(chat_id)), attachments=[], fmt="markdown")
            except Exception:
                pass
        return

    if data == "max:menu:root":
        await ack()
        await rerender(menu_root(is_admin=is_admin))
        return

    # ── Ключи API: только личка (в группе ключ увидели бы все участники) ──
    if data.startswith("max:menu:keys") or data.startswith("max:keys:"):
        if _is_group(recipient):
            await ack("Ключи API настраиваются только в личном чате с ботом.")
            return

        async def _show_keys(note: str = ""):
            item, err = await apikeys_ui.fetch_status(CHATS_SERVICE_URL, chat_id)
            text = apikeys_ui.keys_text(item, err) + (f"\n\n{note}" if note else "")
            att = menu_keys(item, err)
            if message_id:
                try:
                    await client.edit_message(message_id, text, attachments=att, fmt="markdown")
                    return
                except Exception as e:
                    log.warning(f"[apikeys] edit_message fail: {type(e).__name__}")
            await client.send_message(text=text, chat_id=chat_id, fmt="markdown", attachments=att)

        if data in ("max:menu:keys", "max:keys:cancel"):
            if data == "max:keys:cancel":
                try:
                    r = await get_redis()
                    await r.delete(_k_apikey(chat_id, user_id))
                except Exception:
                    pass
            await ack()
            await _show_keys()
            return
        if data == "max:keys:set" or data.startswith("max:keys:set:"):
            prov = apikeys_ui.norm_provider(data[len("max:keys:set:"):] if data.startswith("max:keys:set:") else None)
            try:
                r = await get_redis()
                await r.set(_k_apikey(chat_id, user_id), prov, ex=apikeys_ui.AWAIT_TTL)
            except Exception:
                await ack("Redis недоступен, попробуй позже")
                return
            await ack()
            if message_id:
                try:
                    await client.edit_message(message_id, apikeys_ui.await_text(prov),
                                              attachments=keyboard([[_btn("Отмена", "max:keys:cancel")]]),
                                              fmt=None)
                except Exception:
                    pass
            return
        if data == "max:keys:del" or data.startswith("max:keys:del:"):
            prov = apikeys_ui.norm_provider(data[len("max:keys:del:"):] if data.startswith("max:keys:del:") else None)
            await ack()
            if message_id:
                try:
                    await client.edit_message(
                        message_id, apikeys_ui.delete_question(prov),
                        attachments=keyboard([[_btn("Да, удалить", f"max:keys:delok:{prov}")],
                                              [_btn("Отмена", "max:menu:keys")]]), fmt=None)
                except Exception:
                    pass
            return
        if data == "max:keys:delok" or data.startswith("max:keys:delok:"):
            prov = apikeys_ui.norm_provider(data[len("max:keys:delok:"):] if data.startswith("max:keys:delok:") else None)
            ok = await apikeys_ui.delete(CHATS_SERVICE_URL, chat_id, prov)
            await ack("Ключ удалён" if ok else "Не удалось удалить")
            await _show_keys()
            return
        await ack()
        return
    if data == "max:menu:model":
        await ack()
        await MODELS.refresh()
        s = await get_chat_settings(chat_id)
        await rerender(menu_model(s.get("agent_model")), s)
        return
    if data == "max:menu:tools":
        await ack()
        s = await get_chat_settings(chat_id)
        await rerender(menu_tools(s.get("selected_tools"), is_admin=is_admin), s)
        return
    if data == "max:menu:trigger":
        await ack()
        s = await get_chat_settings(chat_id)
        await rerender(menu_trigger(s.get("trigger_mode")), s)
        return

    from app.menu import menu_alarms, menu_alarm_detail, MAX_ALARM_TITLES
    if data == "max:toggle:proactive":
        s = await get_chat_settings(chat_id)
        cur = s.get("proactive_enabled")
        if cur is None: cur = True
        ok = await save_chat_settings(chat_id, {"proactive_enabled": not cur})
        await ack(("Будильники " + ("выкл" if cur else "вкл")) if ok else "Ошибка")
        s = await get_chat_settings(chat_id)
        triggers = await fetch_chat_triggers(chat_id)
        await rerender(menu_alarms(s, triggers), s)
        return

    if data == "max:menu:alarms":
        await ack()
        s = await get_chat_settings(chat_id)
        triggers = await fetch_chat_triggers(chat_id)
        await rerender(menu_alarms(s, triggers), s)
        return

    if data == "max:alarm:tz":
        try:
            r = await get_redis()
            await r.set(_k_alarmedit(chat_id, user_id), "tz", ex=300)
        except Exception:
            pass
        await ack()
        if message_id:
            try:
                await client.edit_message(message_id, 
                    "Отправь timezone чата в формате IANA, например: `Europe/Moscow` или `Europe/Samara`",
                    attachments=keyboard([[_btn("‹ К будильникам", "max:menu:alarms")]]), fmt="markdown")
            except Exception:
                pass
        return

    if data.startswith("max:alarm:open:"):
        preset_key = data.rsplit(":", 1)[-1]
        trig = await ensure_alarm_trigger(chat_id, user_id, preset_key)
        await ack()
        s = await get_chat_settings(chat_id)
        await rerender(menu_alarm_detail(preset_key, trig), s)
        return

    if data.startswith("max:alarm:edit_time:"):
        preset_key = data.rsplit(":", 1)[-1]
        r = await get_redis()
        await r.set(_k_alarmedit(chat_id, user_id), f"time:{preset_key}", ex=300)
        await ack()
        if message_id:
            try:
                await client.edit_message(message_id,
                    f"Отправь новое время для {MAX_ALARM_TITLES.get(preset_key, preset_key)} в формате `HH:MM` по локальной timezone чата.",
                    attachments=keyboard([[_btn("‹ Назад", f"max:alarm:open:{preset_key}")]]), fmt="markdown")
            except Exception:
                pass
        return

    if data.startswith("max:alarm:edit_prompt:"):
        preset_key = data.rsplit(":", 1)[-1]
        r = await get_redis()
        await r.set(_k_alarmedit(chat_id, user_id), f"prompt:{preset_key}", ex=300)
        await ack()
        if message_id:
            try:
                await client.edit_message(message_id,
                    f"Отправь новый промпт для {MAX_ALARM_TITLES.get(preset_key, preset_key)}. Он будет выполнен как custom_prompt триггера.",
                    attachments=keyboard([[_btn("‹ Назад", f"max:alarm:open:{preset_key}")]]), fmt="markdown")
            except Exception:
                pass
        return

    if data.startswith("max:alarm:toggle:"):
        preset_key = data.rsplit(":", 1)[-1]
        trig = await ensure_alarm_trigger(chat_id, user_id, preset_key)
        cur = bool((trig or {}).get("is_active", True))
        ok = trig and await patch_trigger(chat_id, int(trig["id"]), {"is_active": (not cur)})
        await ack("Сохранено" if ok else "Ошибка")
        trig = await ensure_alarm_trigger(chat_id, user_id, preset_key)
        s = await get_chat_settings(chat_id)
        await rerender(menu_alarm_detail(preset_key, trig), s)
        return

    if data.startswith("max:alarm:clear_prompt:"):
        preset_key = data.rsplit(":", 1)[-1]
        trig = await ensure_alarm_trigger(chat_id, user_id, preset_key)
        ok = trig and await patch_trigger(chat_id, int(trig["id"]), {"prompt": ""}, by=user_id)
        await ack("Промпт очищен" if ok else "Ошибка")
        trig = await ensure_alarm_trigger(chat_id, user_id, preset_key)
        s = await get_chat_settings(chat_id)
        await rerender(menu_alarm_detail(preset_key, trig), s)
        return

    # Кто жал /start (АДМИН, ЗАГЛУШКА: у MAX пока нет start_log на беке)
    if data == "max:admin:startlog":
        if not is_admin:
            await ack("Только для админа")
            return
        await ack()
        if message_id:
            try:
                await client.edit_message(
                    message_id,
                    "**🔒 Кто жал /start**\n\nЖурнал входов скоро — в разработке.",
                    attachments=menu_root(is_admin=is_admin), fmt="markdown")
            except Exception as e:
                log.warning(f"startlog stub edit fail: {e}")
        return

    if data.startswith("max:set:model:"):
        model = data.split(":", 3)[3]
        if not await MODELS.is_known(model):
            await ack("Неизвестная модель")
            return
        ok = await save_chat_settings(chat_id, {"agent_model": model})
        await ack("Сохранено" if ok else "Ошибка")
        s = await get_chat_settings(chat_id)
        await rerender(menu_model(s.get("agent_model")), s)
        return

    if data.startswith("max:set:trigger:"):
        trig = data.split(":", 3)[3]
        if trig not in MAX_TRIGGERS:
            await ack("Неизвестный триггер")
            return
        ok = await save_chat_settings(chat_id, {"trigger_mode": trig})
        await ack("Сохранено" if ok else "Ошибка")
        s = await get_chat_settings(chat_id)
        await rerender(menu_trigger(s.get("trigger_mode")), s)
        return

    if data.startswith("max:tool:"):
        cat = data.split(":", 2)[2]
        allowed_cats = set(MAX_TOOL_CATEGORIES)
        if is_admin:
            allowed_cats |= set(MAX_ADMIN_TOOL_CATEGORIES)
        if cat not in allowed_cats:
            await ack("Недоступно" if cat in MAX_ADMIN_TOOL_CATEGORIES
                      else "Неизвестная категория")
            return
        s = await get_chat_settings(chat_id)
        sel = set(s.get("selected_tools") or [])
        sel.discard(cat) if cat in sel else sel.add(cat)
        ok = await save_chat_settings(chat_id, {"selected_tools": sorted(sel)})
        await ack("Сохранено" if ok else "Ошибка")
        s = await get_chat_settings(chat_id)
        await rerender(menu_tools(s.get("selected_tools"), is_admin=is_admin), s)
        return

    # ── Имя агента: ставим флаг ожидания, следующее сообщение юзера = имя
    if data == "max:menu:name":
        await ack()
        try:
            r = await get_redis()
            await r.set(_k_setname(chat_id, user_id), "1", ex=300)
        except Exception as e:
            log.warning(f"setname flag fail: {e}")
        if client is not None:
            await client.send_message(
                text=("Отправьте новое имя агента одним сообщением.\n"
                      "Для сброса к имени по умолчанию отправьте `-`."),
                chat_id=chat_id, fmt="markdown")
        return

    # ── Сессии
    if data.startswith("max:sess:list:"):
        await ack()
        try:
            page = int(data.split(":", 3)[3])
        except (ValueError, IndexError):
            page = 0
        active = await get_current_session(chat_id)
        items = await list_sessions(chat_id)
        await rerender(menu_sessions(items, page, active))
        return

    if data == "max:sess:new":
        await ack("Новая сессия")
        sid = await create_session(user_id)
        if sid:
            await set_current_session(chat_id, sid)
            await register_session(chat_id, sid)
            log.info(f"session switch(new) chat={chat_id} -> {sid}")
        active = await get_current_session(chat_id)
        items = await list_sessions(chat_id)
        await rerender(menu_sessions(items, 0, active))
        return

    if data.startswith("max:sess:open:"):
        sid = data.split(":", 3)[3]
        await set_current_session(chat_id, sid)
        log.info(f"session switch(open) chat={chat_id} -> {sid}")
        await ack("Переключено")
        active = await get_current_session(chat_id)
        items = await list_sessions(chat_id)
        await rerender(menu_sessions(items, 0, active))
        return

    await ack()


async def handle_update(update: dict) -> None:
    utype = update.get("update_type") or update.get("type")
    track_member(update)
    if utype == "message_callback":
        await handle_callback(update)
        return
    if utype in ("bot_started", "bot_added"):
        chat = (update.get("chat_id") or
                (update.get("message", {}).get("recipient", {}) or {}).get("chat_id"))
        starter = (update.get("user") or {}).get("user_id") or update.get("user_id")
        if chat is not None and client is not None:
            if await is_allowed(int(chat)):
                await cmd_start(int(chat), starter)
            else:
                await client.send_message(
                    text=("Доступ к боту ограничен. Регистрация чата — через "
                          f"{CATCHPM_URL}\nchat_id: {chat}"),
                    chat_id=int(chat), fmt=None)
        return
    if utype in ("bot_admin_permissions_changed", "user_added", "user_removed",
                 "chat_title_changed", "bot_removed", "message_edited",
                 "message_removed", "dialog_removed"):
        return  # явно игнорируем на этом этапе
    if utype != "message_created":
        return
    info = _extract_message(update)
    if not info:
        return
    # Ключ API — первым делом: сообщение не должно попасть ни агенту, ни в буфер, ни в логи.
    if await _consume_apikey(info):
        return
    _words = (info.get("text") or "").strip().split()
    if _words and _words[0].lower() in ("/start", "start"):
        await cmd_start(info["chat_id"], info.get("user_id"))
        return
    # Ввод имени агента: если висит флаг ожидания — следующее сообщение = имя.
    if await _consume_setname(info["chat_id"], info.get("user_id"), info.get("text") or ""):
        return
    if await _consume_alarmedit(info["chat_id"], info.get("user_id"), info.get("text") or ""):
        return
    if not await is_allowed(info["chat_id"]):
        if client is not None:
            await client.send_message(
                text=(f"Доступ к боту ограничен. Регистрация — через {CATCHPM_URL}\n"
                      f"chat_id: {info['chat_id']}"),
                chat_id=info["chat_id"], fmt=None)
        return

    # ── Оркестрация (как в telegram_service) ──────────────────────────────
    # участник уже залогирован в track_member (начало handle_update)

    is_group = info.get("is_group", True)
    approved = True
    if is_group:
        # В группе всегда пишем реплику в буфер (контекст для оркестратора).
        if (info.get("text") or "").strip():
            await buffer_push(info["chat_id"], info.get("username") or "user",
                              info["text"].strip())
        # Прямое обращение (reply на бота / тег по имени) — отвечаем сразу.
        if info.get("is_mention"):
            approved = True
        else:
            # Иначе решает режим чата: mention — молчим, orchestrator — спрашиваем lite-LLM.
            _settings = await get_chat_settings(info["chat_id"])
            trigger_mode = (_settings or {}).get("trigger_mode") or "orchestrator"
            approved = False
            if trigger_mode == "orchestrator" and await orchestrator_allowed(info["chat_id"]):
                lines = await buffer_lines(info["chat_id"])
                approved = await orchestrator_should_respond(info["chat_id"], lines)
        if not approved:
            return
    # Личка (dialog) — всегда обращение к агенту, отвечаем без фильтра.

    # Плашка "Думаю..." сразу на входящее — ответ агента отредактирует её.
    # Для альбома (дебаунс) шлём одну плашку на первое вложение серии.
    if info["chat_id"] not in _thinking_messages:
        await _send_thinking(info["chat_id"])
    reply = await resolve_reply_body(update, client)
    if reply is not None:
        info["text"] = with_reply_text(info["text"], reply)
    # С вложениями — скачиваем и прогоняем через альбом-буфер (дебаунс),
    # чтобы склеить N отдельных апдейтов по одному файлу в один вызов агента.
    if info.get("has_attachments") or (reply or {}).get("attachments"):
        try:
            items = await collect_message_items(update, reply)
        except Exception as e:
            log.error(f"[media] collect fail chat={info['chat_id']}: {e}")
            items = []
        if not items:
            # вложения не скачались — шлём хотя бы текст, если он есть
            if info["text"].strip():
                try:
                    await dispatch_to_agent(info["chat_id"], info["user_id"],
                                            info["username"], info["text"])
                except Exception as e:
                    log.error(f"dispatch fail chat={info['chat_id']}: {e}")
            else:
                # ни файлов, ни текста — снимаем висящую плашку "Думаю..."
                _tm = _thinking_messages.pop(info["chat_id"], None)
                if _tm and client is not None:
                    try:
                        await client.delete_message(_tm)
                    except Exception:
                        pass
            return

        async def _flush(chat_id, text, user_id, username, _mid, flushed_items):
            try:
                await dispatch_to_agent(chat_id, user_id, username, text,
                                        items=flushed_items)
            except Exception as e:
                log.error(f"dispatch(files) fail chat={chat_id}: {e}")

        if reply is not None:
            # A reply is a complete request; chat-wide albums would lose its context.
            await _flush(info["chat_id"], info["text"], info["user_id"],
                         info["username"], info["message_id"], items)
        else:
            await _album.add(info["chat_id"], info, items, _flush)
        return
    try:
        await dispatch_to_agent(info["chat_id"], info["user_id"],
                                info["username"], info["text"])
    except Exception as e:
        log.error(f"dispatch fail chat={info['chat_id']}: {e}")


async def poll_loop() -> None:
    """Long-polling цикл: marker храним локально, передаём следующему запросу."""
    assert client is not None
    marker: int | None = None
    log.info("MAX poll loop стартовал")
    while True:
        try:
            data = await client.get_updates(marker=marker, timeout=POLL_TIMEOUT,
                                            types=UPDATE_TYPES)
            for upd in data.get("updates", []):
                try:
                    await handle_update(upd)
                except Exception as e:
                    log.error(f"handle_update error: {e}")
            new_marker = data.get("marker")
            if new_marker is not None:
                marker = new_marker
        except MaxApiError as e:
            log.error(f"get_updates API error {e.status}: {e.data}")
            await asyncio.sleep(3)
        except Exception as e:
            log.error(f"poll loop error: {e}")
            await asyncio.sleep(3)


# ══════════════════════════════════════════════════════════════
# Push-API (ответ агента → MAX)
# ══════════════════════════════════════════════════════════════
class PushMessageRequest(BaseModel):
    chat_id: str
    text: str
    files: list | None = None
    edit_thinking: bool = False
    agent_message_id: str | None = None
    parse_mode: str | None = "markdown"


class PushMessageResponse(BaseModel):
    ok: bool
    error: str | None = None


class ReasoningRequest(BaseModel):
    chat_id: int
    text: str


@api.post("/max/reasoning")
async def max_reasoning(req: ReasoningRequest):
    """Трансляция reasoning-блока агента в плашку "Думаю...".

    Агент копит живой reasoning целым блоком и шлёт сюда на каждом
    завершённом шаге (reasoning_end). Мы редактируем существующее
    сообщение "Думаю..." (_thinking_messages[chat_id]), показывая последний
    блок курсивом. Это НЕ финал — финал придёт отдельно через push_message
    (он же снимет плашку).

    Fail-safe: любые ошибки гасим — трансляция не критична.
    """
    if client is None:
        return {"ok": False, "error": "bot not ready"}
    text = (req.text or "").strip()
    if not text:
        return {"ok": False, "error": "empty"}
    thinking_mid = _thinking_messages.get(req.chat_id)
    if not thinking_mid:
        # плашки нет (уже снята финалом / не создана) — нечего редактировать
        return {"ok": False, "error": "no thinking message"}
    # Экранируем HTML и оформляем курсивом с индикатором.
    safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    rendered = f"💭 <i>{safe}</i>"
    if len(rendered) > 4000:
        rendered = rendered[:3990] + "...</i>"
    try:
        await client.edit_message(thinking_mid, rendered, fmt="html")
        return {"ok": True}
    except Exception as e:
        log.debug(f"[max-reasoning] edit fail chat={req.chat_id}: {e}")
        return {"ok": False, "error": str(e)}


# ── Фоновые задачи агента (submit_task): статус в чате и побудка ──────────────
# Как в telegram_service: chats-consumer (task_consumer) шлёт сюда события задачи.
# Одна задача = одно сообщение: первое событие его создаёт, следующие редактируют.
# Связка task_id -> mid лежит в Redis (переживает рестарт бота).
MAX_TASK_EDIT_S = float(os.getenv("MAX_TASK_EDIT_S", "5"))      # не чаще одной правки прогресса
MAX_TASK_TTL = int(os.getenv("MAX_TASK_TTL", str(6 * 3600)))
TASK_DONE = ("completed", "failed", "cancelled")
_task_locks: dict[str, asyncio.Lock] = {}
_task_last: dict[str, tuple[float, str]] = {}   # key -> (время правки, текст)


class TaskStatusRequest(BaseModel):
    chat_id: int
    task_id: str
    label: str | None = None
    status: str = "pending"
    progress: dict | None = None
    stages: list | None = None
    elapsed_ms: int | None = None
    error: str | None = None
    awaiting_user: bool = False


class TaskWakeRequest(BaseModel):
    chat_id: int
    request_id: str | None = None
    labels: list[str] = []


def _k_task(chat_id, task_id) -> str:
    return f"max:task:{chat_id}:{task_id}"


def _fmt_duration(ms) -> str:
    try:
        sec = max(0, int(ms) // 1000)
    except (TypeError, ValueError):
        return ""
    if sec < 60:
        return f"{sec} с"
    m, sec = divmod(sec, 60)
    if m < 60:
        return f"{m} мин {sec} с" if sec else f"{m} мин"
    h, m = divmod(m, 60)
    return f"{h} ч {m} мин" if m else f"{h} ч"


def render_task_status(req: TaskStatusRequest) -> str:
    """HTML-текст сообщения о задаче для текущего статуса (тот же, что в TG)."""
    label = html.escape((req.label or req.task_id or "задача")[:120])
    st = (req.status or "pending").lower()
    took = _fmt_duration(req.elapsed_ms) if req.elapsed_ms else ""
    if st == "completed":
        lines = [f"✅ Задача «{label}» выполнена" + (f" за {took}" if took else "")]
        if req.awaiting_user:
            lines.append("Напишите мне, чтобы я разобрал результат.")
        return "\n".join(lines)
    if st == "failed":
        lines = [f"❌ Задача «{label}» завершилась с ошибкой" + (f" через {took}" if took else "")]
        err = (req.error or "").strip()
        if err:
            lines.append(f"<i>{html.escape(err[:300])}</i>")
        if req.awaiting_user:
            lines.append("Напишите мне, чтобы я разобрал результат.")
        return "\n".join(lines)
    if st == "cancelled":
        return f"⏹ Задача «{label}» отменена"
    if st == "pending":
        return f"⏳ Задача «{label}» поставлена на исполнение"
    lines = [f"▶️ Задача «{label}» выполняется"]
    stages = [x for x in (req.stages or []) if isinstance(x, dict)]
    if stages:
        cur = next((i for i, x in enumerate(stages) if x.get("status") in ("active", "running")), None)
        if cur is None:
            cur = sum(1 for x in stages if x.get("status") in ("done", "completed", "skipped")) - 1
        if 0 <= cur < len(stages):
            title = html.escape(str(stages[cur].get("title") or "")[:80])
            lines.append(f"Этап {cur + 1}/{len(stages)}" + (f": {title}" if title else ""))
    prog = req.progress or {}
    pct, ptext = prog.get("percent"), (prog.get("text") or "").strip()
    tail = []
    if isinstance(pct, (int, float)):
        tail.append(f"{int(pct)}%")
    if ptext:
        tail.append(html.escape(ptext[:80]))
    if tail:
        lines.append(" · ".join(tail))
    if took:
        lines.append(f"⏱ {took}")
    return "\n".join(lines)


@api.post("/max/task_status")
async def max_task_status(req: TaskStatusRequest):
    """Создать или обновить сообщение о фоновой задаче. Ошибки не критичны — гасим."""
    if client is None:
        return {"ok": False, "error": "bot not ready"}
    key = _k_task(req.chat_id, req.task_id)
    final = (req.status or "").lower() in TASK_DONE
    text = render_task_status(req)
    lock = _task_locks.setdefault(key, asyncio.Lock())
    async with lock:
        try:
            last = _task_last.get(key)
            now = time.monotonic()
            if last and last[1] == text:
                return {"ok": True, "skipped": "same"}
            if last and not final and now - last[0] < MAX_TASK_EDIT_S:
                return {"ok": True, "skipped": "throttle"}
            r = await get_redis()
            mid = None
            try:
                mid = await r.get(key)
            except Exception as e:
                log.warning(f"[max-task] redis get fail {key}: {e}")
            if mid:
                try:
                    await client.edit_message(mid, text, fmt="html")
                    _task_last[key] = (now, text)
                    return {"ok": True, "message_id": mid}
                except Exception as e:
                    if "not modified" in str(e).lower():
                        _task_last[key] = (now, text)
                        return {"ok": True, "skipped": "same"}
                    log.warning(f"[max-task] edit fail chat={req.chat_id} task={req.task_id}: {e}")
                    if not final:
                        return {"ok": False, "error": str(e)}
                    # сообщение удалили / не редактируется — итог шлём новым
            resp = await client.send_message(text=text, chat_id=req.chat_id, fmt="html", notify=False)
            mid = _extract_mid(resp)
            _task_last[key] = (now, text)
            if mid:
                try:
                    await r.set(key, str(mid), ex=MAX_TASK_TTL)
                except Exception as e:
                    log.warning(f"[max-task] redis set fail {key}: {e}")
            log.info(f"[max-task] chat={req.chat_id} task={req.task_id} status={req.status} mid={mid}")
            return {"ok": True, "message_id": mid}
        except Exception as e:
            log.warning(f"[max-task] status fail chat={req.chat_id} task={req.task_id}: {e}")
            return {"ok": False, "error": str(e)}
        finally:
            if final:
                _task_locks.pop(key, None)
                _task_last.pop(key, None)


@api.post("/max/task_wake")
async def max_task_wake(req: TaskWakeRequest):
    """Агента разбудили результатом задачи: плашка «Проверяю результат…».

    Плашка регистрируется как «Думаю...» (_thinking_messages), поэтому /max/reasoning
    и финальный push_message работают как при обычном вопросе: ответ агента заменит её.
    """
    if client is None:
        return {"ok": False, "error": "bot not ready"}
    if req.chat_id in _thinking_messages:
        return {"ok": True, "skipped": "thinking exists"}
    labels = [html.escape(str(x)[:80]) for x in (req.labels or []) if x][:5]
    if len(labels) > 1:
        what = "задач " + ", ".join(f"«{x}»" for x in labels)
    elif labels:
        what = f"задачи «{labels[0]}»"
    else:
        what = "задачи"
    try:
        resp = await client.send_message(text=f"🔎 Проверяю результат {what}…",
                                         chat_id=req.chat_id, fmt="html")
        mid = _extract_mid(resp)
        if mid:
            _thinking_messages[req.chat_id] = mid
        return {"ok": True, "message_id": mid}
    except Exception as e:
        log.warning(f"[max-task] wake fail chat={req.chat_id}: {e}")
        return {"ok": False, "error": str(e)}


MAX_MSG_LIMIT = 4000


def split_message(text: str, limit: int = MAX_MSG_LIMIT) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts, buf = [], ""
    for line in text.split("\n"):
        if len(buf) + len(line) + 1 > limit:
            if buf:
                parts.append(buf)
            buf = line
        else:
            buf = f"{buf}\n{line}" if buf else line
    if buf:
        parts.append(buf)
    return parts or [text[:limit]]


import base64
import pathlib

# Классификация файла агента → upload-type MAX Bot API v2 (image|video|audio|file).
# kind-подсказка от агента приоритетнее расширения (как в telegram media_voice).
_VOICE_EXTS = {".ogg", ".oga", ".opus"}
_AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".flac", ".wav"}
_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_KIND_TO_MAX = {
    "voice": "audio", "audio": "audio",
    "video": "video",
    "image": "image", "photo": "image",
}


def _max_upload_type(name: str | None, kind: str | None) -> str:
    k = (kind or "").strip().lower()
    if k in _KIND_TO_MAX:
        return _KIND_TO_MAX[k]
    ext = pathlib.Path(name or "").suffix.lower()
    if ext in _VOICE_EXTS or ext in _AUDIO_EXTS:
        return "audio"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _IMAGE_EXTS:
        return "image"
    return "file"


async def _resolve_file_bytes(f: dict) -> bytes | None:
    """Байты файла агента: file_b64 → локальный path → file_url (с agent_service)."""
    if f.get("file_b64"):
        try:
            return base64.b64decode(f["file_b64"])
        except Exception as e:
            log.warning(f"[max-file] b64 decode fail: {e}")
    fpath = f.get("path")
    if fpath and os.path.exists(fpath):
        try:
            return pathlib.Path(fpath).read_bytes()
        except Exception as e:
            log.warning(f"[max-file] read path fail {fpath}: {e}")
    url = f.get("file_url")
    if url:
        if url.startswith("/"):
            url = AGENT_SERVICE_URL.rstrip("/") + url
        try:
            async with httpx.AsyncClient(timeout=120.0) as c:
                r = await c.get(url)
                if r.status_code == 200:
                    return r.content
                log.warning(f"[max-file] pull {url} -> HTTP {r.status_code}")
        except Exception as e:
            log.error(f"[max-file] pull fail {url}: {e}")
    return None


async def _send_agent_file(chat_id: int, f: dict) -> None:
    """Файл из ответа агента → MAX: 2-шаговая загрузка + attach в сообщение."""
    raw = await _resolve_file_bytes(f)
    if not raw:
        log.warning(f"[max-file] нет байтов для {f.get('name')}")
        return
    name = f.get("name") or "file"
    up_type = _max_upload_type(name, f.get("kind"))
    info = await client.upload_file(up_type, name, raw)
    token = info.get("token") or (info.get("photos") and None)
    if not token:
        # для image MAX иногда отдаёт {"photos": {...}} вместо token — берём payload целиком
        if up_type == "image" and isinstance(info.get("photos"), dict):
            attachment = {"type": "image", "payload": info}
        else:
            log.warning(f"[max-file] upload без token: {info}")
            return
    else:
        attachment = {"type": up_type, "payload": {"token": token}}
    # send_message_with_attachment ретраит POST /messages при
    # attachment.not.ready (файл ещё обрабатывается на стороне MAX после upload).
    await client.send_message_with_attachment(
        text=f.get("caption") or "",
        chat_id=chat_id,
        attachments=[attachment],
        fmt=None,
    )
    log.info(f"[max-file] отправлен {name} как {up_type}")


@api.post("/push_message", response_model=PushMessageResponse)
async def push_message(req: PushMessageRequest):
    if client is None:
        raise HTTPException(status_code=503, detail="MAX bot не инициализирован")

    # chat_id для доставки в MAX ДОЛЖЕН быть числовым (физический max_chat_id).
    # consumer присылает его из bot_message.max_chat_id; если прилетит нечисловой
    # (напр. session_id-UUID при старом контракте) — не роняем 500, логируем и выходим.
    try:
        cid = int(req.chat_id)
    except (TypeError, ValueError):
        log.error(f"push_message: нечисловой chat_id={req.chat_id!r} — доставка невозможна")
        return PushMessageResponse(ok=False, error=f"non-numeric chat_id: {req.chat_id}")

    # файлы агента (если пришли) — грузим и шлём отдельными сообщениями-вложениями
    if req.files:
        for f in req.files:
            try:
                await _send_agent_file(cid, f)
            except MaxApiError as e:
                log.warning(f"[max-file] API error {e.status}: {e.data}")
            except Exception as e:
                log.warning(f"[max-file] push file fail: {e}")

    thinking_mid = _thinking_messages.pop(cid, None)

    if not req.text:
        # Ответ без текста (напр. только файлы): снимаем висящую плашку.
        if thinking_mid:
            try:
                if req.files:
                    await client.delete_message(thinking_mid)
                else:
                    await client.edit_message(thinking_mid, "✅", fmt=None)
            except Exception as e:
                log.warning(f"thinking cleanup fail chat={cid}: {e}")
        return PushMessageResponse(ok=True)
    fmt = (req.parse_mode or "markdown").lower()
    if fmt not in ("markdown", "html"):
        fmt = None
    try:
        first = True
        for chunk in split_message(req.text):
            if first and thinking_mid:
                # Первый чанк заменяет плашку "Думаю..." через edit.
                try:
                    await client.edit_message(thinking_mid, chunk, fmt=fmt)
                except Exception as e:
                    log.warning(f"edit thinking fail chat={cid}: {e}; фоллбэк send")
                    await client.send_message(text=chunk, chat_id=cid, fmt=fmt)
            else:
                await client.send_message(text=chunk, chat_id=cid, fmt=fmt)
            first = False
        # Ответ агента — в буфер оркестратора (чтобы видел продолжение диалога).
        try:
            await buffer_push_agent(cid, None, req.text)
        except Exception as e:
            log.warning(f"buffer_push_agent fail chat={cid}: {e}")
        return PushMessageResponse(ok=True)
    except MaxApiError as e:
        log.error(f"push_message API error {e.status}: {e.data}")
        return PushMessageResponse(ok=False, error=str(e))
    except Exception as e:
        log.error(f"push_message error: {e}")
        return PushMessageResponse(ok=False, error=str(e))


@api.get("/health")
async def health():
    bot_ok = client is not None
    poll_ok = _poll_task is not None and not _poll_task.done()
    return {"ok": bot_ok, "polling": poll_ok}


# ══════════════════════════════════════════════════════════════
# Lifecycle
# ══════════════════════════════════════════════════════════════
@api.on_event("startup")
async def _startup():
    global client, _poll_task, _bot_id, _bot_name, _bot_username
    client = MaxClient(MAX_TOKEN_API)
    try:
        me = await client.get_me()
        _bot_id = me.get("user_id")
        _bot_name = me.get("name")
        _bot_username = me.get("username")
        log.info(f"MAX bot: {_bot_name} (user_id={_bot_id}, username={_bot_username})")
    except Exception as e:
        log.error(f"get_me не удался (продолжаю): {e}")
    try:
        await client.set_commands([
            {"name": "start", "description": "Настройки агента для этого чата"},
        ])
    except Exception as e:
        log.warning(f"set_commands не удался (продолжаю): {e}")
    _poll_task = asyncio.create_task(poll_loop())
    global _scheduler
    _scheduler = build_scheduler()
    _scheduler.start()


@api.on_event("shutdown")
async def _shutdown():
    global _poll_task, _scheduler
    if _poll_task:
        _poll_task.cancel()
    if client:
        await client.close()
    if '_scheduler' in globals() and _scheduler:
        _scheduler.shutdown()


def main():
    uvicorn.run(api, host="0.0.0.0", port=MAX_PUSH_PORT, log_level="info")


if __name__ == "__main__":
    main()
