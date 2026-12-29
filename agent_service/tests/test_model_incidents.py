"""Подтверждение сбоя и наблюдатель за восстановлением (agent/model_incidents.py)."""
import asyncio
import json

import fakeredis.aioredis
import pytest

from agent import model_incidents as mi

GROUPS = {"cloud.ru": ["coder", "designer", "deepseek"]}
INFO = {t: {"tag": t, "provider": "cloud.ru", "label": t.title(), "setting_key": t} for t in GROUPS["cloud.ru"]}


class Env:
    def __init__(self, up=None):
        self.r = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.up = dict(up or {})
        self.pings, self.events, self.sleeps = [], [], []
        self.now = 1000.0
        self.script = []                               # очередь состояний up для тиков наблюдателя

        async def redis():
            return self.r

        async def ping(tags):
            if self.script:
                self.up = self.script.pop(0)
            self.pings.append(list(tags))
            return {t: bool(self.up.get(t)) for t in tags}

        async def notify(ev):
            self.events.append(ev)
            # ведём себя как chats_service: ключи открытых инцидентов
            key = mi.incident_key(ev["provider"], ev.get("model"))
            if ev["action"] == "open":
                if not await self.r.exists(key):
                    await self.r.set(key, json.dumps({"provider": ev["provider"], "model": ev.get("model") or "*",
                                                      "started_at": self.now}))
                    await self.r.sadd(mi.OPEN_SET, key)
            else:
                await self.r.delete(key)
                await self.r.srem(mi.OPEN_SET, key)
            return {}

        async def sleep(d):
            self.sleeps.append(d)
            self.now += d

        self.m = mi.IncidentMonitor(redis, ping=ping, notify=notify, groups=lambda: GROUPS,
                                    info=INFO.get, sleep=sleep, clock=lambda: self.now)
        self.m.ensure_watcher = lambda: None             # наблюдатель в тестах запускаем явно


def run(c):
    return asyncio.run(c)


def test_transient_failure_opens_nothing():
    e = Env(up={"coder": 1, "designer": 1, "deepseek": 1})
    assert run(e.m.report_failure("designer", 56)) == "transient"
    assert e.events == []


def test_one_model_down_opens_model_incident_with_user():
    e = Env(up={"coder": 1, "designer": 0, "deepseek": 1})
    assert run(e.m.report_failure("designer", 56)) == "open-models"
    assert e.events == [{"action": "open", "provider": "cloud.ru", "model": "designer",
                         "label": "Designer", "setting_key": "designer", "user_id": 56}]


def test_all_models_down_opens_provider_incident():
    e = Env(up={})
    assert run(e.m.report_failure("designer", 56)) == "open-provider"
    assert e.events == [{"action": "open", "provider": "cloud.ru", "model": None, "user_id": 56}]


def test_known_incident_only_adds_user_without_ping():
    e = Env(up={})
    run(e.m.report_failure("designer", 56))
    e.pings.clear(); e.events.clear()
    assert run(e.m.report_failure("coder", 7)) == "known"
    assert e.pings == [] and e.events[0]["model"] is None and e.events[0]["user_id"] == 7


def test_parallel_check_is_throttled():
    e = Env(up={"designer": 1, "coder": 1})
    async def both():
        await e.r.set(mi.CHECK_LOCK.format(provider="cloud.ru"), "1")
        return await e.m.report_failure("designer", 56)
    assert run(both()) == "busy" and e.pings == []


def test_watcher_backoff_capped_at_3_min_and_recovers_after_two_oks():
    e = Env(up={"coder": 1, "designer": 0, "deepseek": 1})
    assert run(e.m.report_failure("designer", 56)) == "open-models"
    e.events.clear()
    e.script = [{}] * 5 + [{"designer": 1}, {"designer": 1}]
    run(e.m.watch())
    assert e.sleeps == [60, 120, 180, 180, 180, 60]       # растёт до 3 мин, после 1-го ok — снова 60 с
    assert e.events == [{"action": "close", "provider": "cloud.ru", "model": "designer",
                         "label": "Designer", "setting_key": "designer", "resolution": "recovered"}]
    assert not run(e.r.exists(mi.WATCHER_LOCK))


def test_provider_partial_recovery_splits_into_model_incidents():
    e = Env(up={})
    run(e.m.report_failure("designer", 56))
    e.events.clear()
    e.script = [{"coder": 1}, {"coder": 1}, {"coder": 1, "designer": 1, "deepseek": 1},
                {"coder": 1, "designer": 1, "deepseek": 1}]
    run(e.m.watch())
    acts = [(ev["action"], ev["model"]) for ev in e.events]
    assert acts[:3] == [("close", None), ("open", "designer"), ("open", "deepseek")]
    assert sorted(acts[3:]) == [("close", "deepseek"), ("close", "designer")]


def test_watcher_expires_old_incident_silently():
    e = Env(up={})
    run(e.m.report_failure("designer", 56))
    e.events.clear()
    e.now += mi.MAX_AGE + 1
    run(e.m.watch())
    assert e.events == [{"action": "close", "provider": "cloud.ru", "model": None, "resolution": "expired"}]


def test_second_watcher_does_not_start_when_lock_held():
    e = Env(up={})
    run(e.m.report_failure("designer", 56))
    async def go():
        await e.r.set(mi.WATCHER_LOCK, "other")
        await e.m.watch()
    run(go())
    assert e.sleeps == [] and run(e.r.get(mi.WATCHER_LOCK)) == "other"


def test_provider_helpers_group_by_gateway_host():
    from agent.core.agent_provider import get_provider_groups, get_model_incident_info, provider_of_url
    assert provider_of_url("https://foundation-models.api.cloud.ru/v1") == "cloud.ru"
    groups = get_provider_groups()
    assert "designer" in groups["cloud.ru"]
    assert get_model_incident_info("designer")["setting_key"] == "claude"
