"""Инциденты недоступности моделей: подтверждение сбоя и наблюдение за восстановлением.

Фоновой проверки моделей нет. Всё начинается, когда ход агента упал с ошибкой
провайдера (event_loop, ветка _is_provider_down):

1. report_failure(tag, user_id) пингует все модели того же провайдера.
   - модель ответила -> сбой разовый, инцидента нет;
   - не отвечает ни одна модель провайдера -> инцидент провайдера (model=None, push всем);
   - не отвечают отдельные модели -> инцидент на каждую (push пользователям этой модели).
2. Открытие/закрытие, запись в model_incidents, ключи Redis и push делает chats_service
   (POST /internal/model_incident). Отсюда уходит только событие.
3. Пока есть открытые инциденты, работает один наблюдатель (Redis-лок на все реплики):
   пинг раз в 60 с, без изменений интервал растёт до 180 с. Два успешных пинга подряд —
   восстановление. Через 6 ч инцидент закрывается без уведомления (expired).

Ключи Redis (пишет chats_service, читает наблюдатель):
  model_incidents:open              set ключей открытых инцидентов
  model_incident:{provider}:{model} JSON {id, provider, model, label, setting_key, comment, started_at};
                                    model="*" — недоступен весь провайдер
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
OPEN_SET = "model_incidents:open"
WATCHER_LOCK = "model_incident:watcher"
CHECK_LOCK = "model_incident:check:{provider}"
ALL = "*"

BACKOFF_MIN = float(os.getenv("MODEL_INCIDENT_BACKOFF_MIN", "60"))
BACKOFF_MAX = float(os.getenv("MODEL_INCIDENT_BACKOFF_MAX", "180"))
RECOVER_OKS = 2                                   # успешных пингов подряд до восстановления
MAX_AGE = float(os.getenv("MODEL_INCIDENT_MAX_AGE", str(6 * 3600)))
CHECK_TTL = 60                                    # не пинговать провайдера чаще раза в минуту
PING_TIMEOUT = 20.0
LOCK_TTL = 600


def incident_key(provider: str, model: str | None) -> str:
    return f"model_incident:{provider}:{model or ALL}"


def _chats_url() -> str:
    return os.getenv("CHATS_SERVICE_URL") or f"http://chats_service:{os.getenv('PORT_CHATS_SERVICE', '8001')}"


async def _default_ping(tags: list[str]) -> dict[str, bool]:
    """Минимальный вызов каждой модели общим ключом. {tag: up}."""
    from langchain_core.messages import HumanMessage
    from agent.core.agent_provider import get_provider_models_for_ping
    factories = get_provider_models_for_ping()

    async def one(tag):
        entry = factories.get(tag)
        if entry is None:
            return tag, False
        try:
            await asyncio.wait_for(entry[1]().ainvoke([HumanMessage(content="ping")]), timeout=PING_TIMEOUT)
            return tag, True
        except Exception as e:
            logger.info("[incident] ping %s: %s", tag, str(e)[:160] or type(e).__name__)
            return tag, False

    return dict(await asyncio.gather(*(one(t) for t in tags)))


async def _default_notify(event: dict) -> dict:
    import httpx
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(f"{_chats_url()}/internal/model_incident", json=event)
        r.raise_for_status()
        return r.json()


class IncidentMonitor:
    def __init__(self, redis_getter: Callable[[], Awaitable], *, ping=None, notify=None,
                 groups: Callable[[], dict] | None = None, info: Callable[[str], dict | None] | None = None,
                 sleep=asyncio.sleep, clock=time.time):
        self._redis_getter = redis_getter
        self._ping = ping or _default_ping
        self._notify = notify or _default_notify
        if groups is None or info is None:
            from agent.core.agent_provider import get_provider_groups, get_model_incident_info
            groups, info = groups or get_provider_groups, info or get_model_incident_info
        self._groups = groups
        self._info = info
        self._sleep = sleep
        self._clock = clock
        self._task: asyncio.Task | None = None
        self.delays: list[float] = []             # для тестов: паузы наблюдателя

    # ── события в chats_service ──────────────────────────────────────
    def _event(self, action: str, provider: str, tag: str | None, **extra) -> dict:
        ev = {"action": action, "provider": provider, "model": tag}
        if tag:
            inf = self._info(tag) or {}
            ev.update(label=inf.get("label") or tag, setting_key=inf.get("setting_key") or tag)
        ev.update({k: v for k, v in extra.items() if v is not None})
        return ev

    async def _send(self, ev: dict) -> dict:
        try:
            return await self._notify(ev) or {}
        except Exception as e:
            logger.warning("[incident] chats_service не принял %s %s/%s: %s",
                           ev.get("action"), ev.get("provider"), ev.get("model"), e)
            return {}

    # ── сбой во время хода агента ────────────────────────────────────
    def schedule_report(self, tag: str, user_id=None) -> None:
        """Из event_loop: не задерживает ответ пользователю, ошибки только в лог."""
        async def run():
            try:
                await self.report_failure(tag, user_id)
            except Exception as e:
                logger.warning("[incident] report_failure %s: %s", tag, e)
        try:
            asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            pass

    async def report_failure(self, tag: str, user_id=None) -> str:
        """Итог: open-provider | open-models | known | transient | busy | skip."""
        inf = self._info(tag)
        if not inf:
            return "skip"
        provider = inf["provider"]
        try:
            uid = int(user_id) if user_id is not None and int(user_id) > 0 else None
        except (TypeError, ValueError):
            uid = None
        r = await self._redis_getter()
        if r is None:
            return "skip"
        for key, model in ((incident_key(provider, None), None), (incident_key(provider, tag), tag)):
            if await r.exists(key):
                # инцидент уже открыт: запомнить пользователя для push о восстановлении
                if uid:
                    await self._send(self._event("open", provider, model, user_id=uid))
                self.ensure_watcher()
                return "known"
        if not await r.set(CHECK_LOCK.format(provider=provider), "1", nx=True, ex=CHECK_TTL):
            return "busy"
        tags = list(self._groups().get(provider) or [tag])
        up = await self._ping(tags)
        down = [t for t in tags if not up.get(t)]
        if tag not in down and len(down) < len(tags):
            logger.info("[incident] %s отвечает на пинг, сбой разовый", tag)
            return "transient"
        if len(down) == len(tags):
            logger.warning("[incident] %s: не отвечает ни одна модель (%s)", provider, ", ".join(tags))
            await self._send(self._event("open", provider, None, user_id=uid))
            result = "open-provider"
        else:
            logger.warning("[incident] %s: не отвечают %s", provider, ", ".join(down))
            for t in down:
                await self._send(self._event("open", provider, t, user_id=uid if t == tag else None))
            result = "open-models"
        self.ensure_watcher()
        return result

    # ── наблюдатель ──────────────────────────────────────────────────
    def ensure_watcher(self) -> asyncio.Task | None:
        if self._task is not None and not self._task.done():
            return self._task
        try:
            self._task = asyncio.get_running_loop().create_task(self._watch_safe())
        except RuntimeError:
            return None
        return self._task

    async def _watch_safe(self):
        try:
            await self.watch()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("[incident] наблюдатель упал: %s", e)

    async def _open_incidents(self, r) -> list[dict]:
        out = []
        for key in sorted(await r.smembers(OPEN_SET)):
            raw = await r.get(key)
            try:
                inc = json.loads(raw) if raw else None
            except Exception:
                inc = None
            if not isinstance(inc, dict) or not inc.get("provider"):
                await r.srem(OPEN_SET, key)
                continue
            inc["_key"] = key
            out.append(inc)
        return out

    async def watch(self) -> None:
        r = await self._redis_getter()
        if r is None:
            return
        token = uuid.uuid4().hex
        if not await r.set(WATCHER_LOCK, token, nx=True, ex=LOCK_TTL):
            return                                 # наблюдает другая реплика
        oks: dict[str, int] = {}
        delay = None
        try:
            while True:
                incidents = await self._open_incidents(r)
                if not incidents:
                    return
                groups = self._groups()
                need: list[str] = []
                for inc in incidents:
                    tags = groups.get(inc["provider"], []) if inc.get("model") in (None, ALL) else [inc["model"]]
                    need += [t for t in tags if t not in need]
                up = await self._ping(need) if need else {}
                changed = False
                for inc in incidents:
                    key, provider, model = inc["_key"], inc["provider"], inc.get("model")
                    model = None if model in (None, ALL) else model
                    if self._clock() - float(inc.get("started_at") or self._clock()) > MAX_AGE:
                        await self._send(self._event("close", provider, model, resolution="expired"))
                        oks.pop(key, None)
                        changed = True
                        continue
                    tags = groups.get(provider, []) if model is None else [model]
                    oks[key] = oks.get(key, 0) + 1 if any(up.get(t) for t in tags) else 0
                    if oks[key] < RECOVER_OKS:
                        continue
                    oks.pop(key, None)
                    changed = True
                    await self._send(self._event("close", provider, model, resolution="recovered"))
                    if model is None:
                        # провайдер ожил частично: оставшиеся модели — отдельные инциденты
                        for t in tags:
                            if not up.get(t):
                                await self._send(self._event("open", provider, t))
                if changed and not await r.scard(OPEN_SET):
                    return                             # всё закрыто — без лишней паузы
                await r.expire(WATCHER_LOCK, LOCK_TTL)
                if delay is None or changed or any(oks.values()):
                    delay = BACKOFF_MIN               # второй успешный пинг ждём без долгой паузы
                else:
                    delay = min(delay * 2, BACKOFF_MAX)
                self.delays.append(delay)
                await self._sleep(delay)
        finally:
            try:
                if await r.get(WATCHER_LOCK) == token:
                    await r.delete(WATCHER_LOCK)
            except Exception:
                pass


_redis = None


async def _get_redis():
    global _redis
    if _redis is None:
        try:
            import redis.asyncio as aioredis
            _redis = aioredis.from_url(REDIS_URL, decode_responses=True)
        except Exception as e:
            logger.warning("[incident] Redis недоступен: %s", e)
            return None
    return _redis


_monitor: IncidentMonitor | None = None


def monitor() -> IncidentMonitor:
    global _monitor
    if _monitor is None:
        _monitor = IncidentMonitor(_get_redis)
    return _monitor
