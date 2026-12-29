"""Инциденты недоступности моделей: таблица model_incidents, ключи Redis и Web Push.

Событие приходит от agent_service (agent/model_incidents.py) на POST /internal/model_incident
уже после подтверждающего пинга:
  {"action": "open"|"close", "provider": "cloud.ru", "model": "designer"|null,
   "label": "Claude", "setting_key": "claude", "user_id": 56, "resolution": "recovered"|"expired"}

Кому push:
  model=null (не отвечает ни одна модель провайдера) — всем с notify_enabled;
  модель — выбравшим её (user_settings.selected_model = setting_key) и столкнувшимся со сбоем.
Восстановление уходит тем же людям, тег уведомления общий, поэтому «снова работает»
заменяет «недоступна» в шторке. expired/merged закрываются без уведомления.

Redis (читает наблюдатель agent_service):
  model_incidents:open                    set ключей открытых инцидентов
  model_incident:{provider}:{model|*}     JSON {id, provider, model, label, setting_key, title, comment, started_at}
  model_incident:{provider}:{model|*}:users  set user_id, кто столкнулся со сбоем
"""
from __future__ import annotations

import json
import logging

from app.push_sender import PushSender

logger = logging.getLogger(__name__)

OPEN_SET = "model_incidents:open"
ALL = "*"
KEY_TTL = 7 * 3600            # дольше MAX_AGE наблюдателя (6 ч): ключ не исчезнет раньше закрытия
DOWN_PUSH_TTL = 600           # «недоступна» не должна прийти после восстановления
UP_PUSH_TTL = 3600
RESOLUTIONS = ("recovered", "expired", "merged")


def incident_key(provider: str, model: str | None) -> str:
    return f"model_incident:{provider}:{model or ALL}"


def texts(provider: str, model: str | None, label: str | None, state: str) -> tuple[str, str]:
    """(title, body). Для сбоя провайдера один текст на всех, без перечня моделей."""
    if model is None:
        if state == "down":
            return (f"Модели {provider} недоступны",
                    f"Сейчас не отвечает ни одна модель провайдера {provider}. Сообщим, когда заработают.")
        return f"Модели {provider} снова работают", "Можно продолжать работу."
    name = label or model
    if state == "down":
        return (f"Модель {name} недоступна",
                f"{name} не отвечает у провайдера {provider}. Сообщим, когда заработает. "
                "Пока можно выбрать другую модель.")
    return f"Модель {name} снова работает", "Можно продолжать работу."


def push_payload(provider: str, model: str | None, title: str, body: str) -> dict:
    return {"title": title, "body": body, "chat_id": None,
            "tag": f"model-{provider}-{model or 'all'}", "url": "/"}


def _uid(v) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


async def _push(idb, push_db, sender: PushSender, vapid_getter, *, everyone, setting_key, users,
                payload, ttl) -> int:
    for ep in sender.drain_dead():
        try:
            await push_db.delete_subscription(ep)
        except Exception as e:
            logger.warning("[incident] не удалось удалить подписку: %s", e)
    subs = await idb.audience(everyone, setting_key, users)
    if not subs:
        return 0
    vapid = await vapid_getter()
    if vapid is None:
        logger.warning("[incident] нет VAPID-ключа, push не отправлен")
        return 0
    return sender.enqueue(subs, payload, vapid, ttl=ttl)


async def handle_event(ev: dict, idb, push_db, redis, sender: PushSender, vapid_getter) -> dict:
    action = ev.get("action")
    provider = str(ev.get("provider") or "").strip()
    model = (str(ev.get("model")).strip() or None) if ev.get("model") not in (None, ALL) else None
    if action not in ("open", "close") or not provider:
        raise ValueError("action open|close и provider обязательны")
    key = incident_key(provider, model)
    users_key = f"{key}:users"
    uid = _uid(ev.get("user_id"))
    label = ev.get("label") or model
    setting_key = ev.get("setting_key") or model

    if action == "open":
        title, body = texts(provider, model, label, "down")
        row, created = await idb.open(provider, model, body)
        if uid:
            await redis.sadd(users_key, uid)
            await redis.expire(users_key, KEY_TTL)
        if not row:
            return {"opened": False}
        started = row.get("started_at")
        doc = {"id": row["id"], "provider": provider, "model": model or ALL, "label": label,
               "setting_key": setting_key, "title": title, "comment": row.get("comment") or body,
               "started_at": started.timestamp() if hasattr(started, "timestamp") else started}
        # уже открытый инцидент: ключ восстанавливаем, если Redis его потерял (иначе наблюдатель не увидит)
        await redis.set(key, json.dumps(doc, ensure_ascii=False), ex=KEY_TTL, nx=not created)
        await redis.sadd(OPEN_SET, key)
        if not created:
            return {"opened": False, "id": row["id"]}
        logger.warning("[incident] открыт #%s %s/%s: %s", row["id"], provider, model or ALL, doc["comment"])
        if model is None:
            # весь провайдер: инциденты отдельных моделей поглощены, их пользователи получат общий push
            for m in await idb.close_models(provider, "merged"):
                mkey = incident_key(provider, m["model"])
                await redis.delete(mkey, f"{mkey}:users")
                await redis.srem(OPEN_SET, mkey)
        users = [int(x) for x in await redis.smembers(users_key)]
        n = await _push(idb, push_db, sender, vapid_getter, everyone=model is None, setting_key=setting_key,
                        users=users, payload=push_payload(provider, model, title, body), ttl=DOWN_PUSH_TTL)
        return {"opened": True, "id": row["id"], "pushed": n}

    resolution = ev.get("resolution") if ev.get("resolution") in RESOLUTIONS else "recovered"
    raw = await redis.get(key)
    try:
        doc = json.loads(raw) if raw else {}
    except Exception:
        doc = {}
    users = [int(x) for x in await redis.smembers(users_key)]
    row = await idb.close(provider, model, resolution)
    await redis.delete(key, users_key)
    await redis.srem(OPEN_SET, key)
    if row is None:
        return {"closed": False}
    logger.warning("[incident] закрыт #%s %s/%s: %s", row["id"], provider, model or ALL, resolution)
    if resolution != "recovered":
        return {"closed": True, "id": row["id"], "pushed": 0}
    title, body = texts(provider, model, doc.get("label") or label, "up")
    n = await _push(idb, push_db, sender, vapid_getter, everyone=model is None,
                    setting_key=doc.get("setting_key") or setting_key, users=users,
                    payload=push_payload(provider, model, title, body), ttl=UP_PUSH_TTL)
    return {"closed": True, "id": row["id"], "pushed": n}
