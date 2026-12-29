"""Админская рассылка Web Push: одному пользователю по user_id или всем.

Вызывается из agent_service (тул send_push_notification, только админ) через
POST /internal/push/send. Наружу путь не проксируется.

Перед отправкой проверяем, есть ли кому слать, и сразу отвечаем статусом:
  user_not_found   — у пользователя нет строки в user_settings (уведомления не включал);
  notify_disabled  — notify_enabled = false;
  no_subscriptions — уведомления включены, но браузер не подписан ни на одном gw;
  vapid_missing    — нет VAPID-ключа;
  duplicate        — та же рассылка уже ушла за последние DEDUP_TTL секунд.

Одному пользователю шлём синхронно (в потоке) и возвращаем реальный статус каждой
подписки. Всем — сначала dry-run с числом получателей, отправка только с confirm=true,
через очередь PushSender. Фильтр viewing (открытая вкладка) здесь не применяется.
"""
import asyncio
import hashlib
import logging
import time

from app.push_sender import DEAD_STATUSES, _ep

logger = logging.getLogger(__name__)

TITLE_LIMIT = 80
BODY_LIMIT = 300
URL_LIMIT = 300
DEFAULT_TITLE = "AuGent"
ADMIN_PUSH_TTL = 24 * 3600
DEDUP_TTL = 60
DEDUP_KEY = "admin_push:dedup:{h}"


def _uid(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def validate(req: dict) -> dict:
    """Нормализует запрос. ValueError с понятным текстом — для 400 и для агента."""
    text = str(req.get("text") or "").strip()
    if not text:
        raise ValueError("text пустой")
    if len(text) > BODY_LIMIT:
        raise ValueError(f"text длиннее {BODY_LIMIT} символов ({len(text)})")
    title = str(req.get("title") or "").strip() or DEFAULT_TITLE
    if len(title) > TITLE_LIMIT:
        raise ValueError(f"title длиннее {TITLE_LIMIT} символов ({len(title)})")
    url = str(req.get("url") or "/").strip() or "/"
    # только относительный путь своего сайта: //host и схемы уводят на чужой домен
    if not url.startswith("/") or url.startswith("//") or len(url) > URL_LIMIT:
        raise ValueError("url должен быть относительным путём сайта, например /")
    all_users = bool(req.get("all_users"))
    uid = _uid(req.get("user_id"))
    if req.get("user_id") not in (None, "", 0) and uid is None:
        raise ValueError("user_id должен быть положительным числом")
    if all_users == (uid is not None):
        raise ValueError("укажи ровно одно: user_id или all_users=true")
    return {"text": text, "title": title, "url": url, "all_users": all_users, "user_id": uid,
            "confirm": bool(req.get("confirm")), "actor": _uid(req.get("actor_user_id"))}


def payload(title: str, text: str, url: str, now_ms: int | None = None) -> dict:
    # уникальный tag: с одинаковым новое уведомление молча заменило бы прошлое в шторке
    return {"title": title, "body": text, "chat_id": None,
            "tag": f"admin-{now_ms or int(time.time() * 1000)}", "url": url}


def dedup_key(target: str, title: str, text: str) -> str:
    h = hashlib.sha256(f"{target}\n{title}\n{text}".encode()).hexdigest()[:32]
    return DEDUP_KEY.format(h=h)


async def _drain(push_db, sender) -> None:
    for ep in sender.drain_dead():
        try:
            await push_db.delete_subscription(ep)
        except Exception as e:
            logger.warning("[admin-push] не удалось удалить подписку %s: %s", _ep(ep), e)


def _send_one(sender, sub: dict, data: dict, vapid) -> dict:
    import json
    try:
        resp = sender._send(sub, json.dumps(data, ensure_ascii=False), vapid, ADMIN_PUSH_TTL)
        return {"gw": sub.get("gw"), "status": getattr(resp, "status_code", 201), "ok": True}
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return {"gw": sub.get("gw"), "status": status, "ok": False,
                "dead": status in DEAD_STATUSES, "error": str(e)[:200]}


async def _send_user(req, push_db, redis, sender, vapid_getter) -> dict:
    uid = req["user_id"]
    st = await push_db.user_push_status(uid)
    if st is None:
        return {"ok": False, "status": "user_not_found", "user_id": uid,
                "hint": "нет строки в user_settings: пользователь не включал уведомления"}
    if not st:
        return {"ok": False, "status": "notify_disabled", "user_id": uid}
    subs = await push_db.list_user_subscriptions(uid)
    if not subs:
        return {"ok": False, "status": "no_subscriptions", "user_id": uid,
                "hint": "уведомления включены, но ни один браузер не подписан"}
    vapid = await vapid_getter()
    if vapid is None:
        return {"ok": False, "status": "vapid_missing"}
    key = dedup_key(f"user:{uid}", req["title"], req["text"])
    if redis is not None and not await redis.set(key, "1", ex=DEDUP_TTL, nx=True):
        return {"ok": False, "status": "duplicate", "user_id": uid,
                "hint": f"такое же уведомление уже отправлено за последние {DEDUP_TTL} с"}
    data = payload(req["title"], req["text"], req["url"])
    results = await asyncio.gather(*(asyncio.to_thread(_send_one, sender, s, data, vapid) for s in subs))
    dead = 0
    for s, r in zip(subs, results):
        if r.get("dead"):
            dead += await push_db.delete_subscription(s["endpoint"], user_id=uid)
    delivered = sum(1 for r in results if r["ok"])
    logger.warning("[admin-push] admin=%s → user=%s: доставлено %d/%d, мёртвых удалено %d, title=%r",
                   req["actor"], uid, delivered, len(subs), dead, req["title"])
    return {"ok": delivered > 0, "status": "sent" if delivered else "failed", "user_id": uid,
            "subscriptions": len(subs), "delivered": delivered, "dead_removed": dead,
            "results": [{k: v for k, v in r.items() if k != "dead"} for r in results]}


async def _send_all(req, push_db, redis, sender, vapid_getter) -> dict:
    subs = await push_db.list_all_push_recipients()
    users = len({s["user_id"] for s in subs})
    by_gw = {}
    for s in subs:
        by_gw[s["gw"]] = by_gw.get(s["gw"], 0) + 1
    if not subs:
        return {"ok": False, "status": "no_subscriptions", "users": 0}
    if not req["confirm"]:
        return {"ok": True, "status": "dry_run", "users": users, "subscriptions": len(subs), "by_gw": by_gw,
                "hint": "ничего не отправлено; покажи число админу и повтори с confirm=true после его согласия"}
    vapid = await vapid_getter()
    if vapid is None:
        return {"ok": False, "status": "vapid_missing"}
    key = dedup_key("all", req["title"], req["text"])
    if redis is not None and not await redis.set(key, "1", ex=DEDUP_TTL, nx=True):
        return {"ok": False, "status": "duplicate",
                "hint": f"такая же рассылка уже ушла за последние {DEDUP_TTL} с"}
    await _drain(push_db, sender)
    queued = sender.enqueue(subs, payload(req["title"], req["text"], req["url"]), vapid, ttl=ADMIN_PUSH_TTL)
    logger.warning("[admin-push] admin=%s → всем: users=%d, в очереди %d/%d, title=%r",
                   req["actor"], users, queued, len(subs), req["title"])
    return {"ok": queued > 0, "status": "queued", "users": users, "subscriptions": len(subs),
            "queued": queued, "by_gw": by_gw}


async def handle_send(raw: dict, push_db, redis, sender, vapid_getter) -> dict:
    req = validate(raw if isinstance(raw, dict) else {})
    if req["all_users"]:
        return await _send_all(req, push_db, redis, sender, vapid_getter)
    return await _send_user(req, push_db, redis, sender, vapid_getter)
