"""Инциденты моделей: запись, ключи Redis, кому уходит push (app/model_incidents.py)."""
import asyncio
import datetime as dt
import json

from app import model_incidents as mi
from app.push_sender import PushSender


class FakeRedis:
    def __init__(self):
        self.kv, self.sets = {}, {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def delete(self, *ks):
        for k in ks:
            self.kv.pop(k, None)
            self.sets.pop(k, None)

    async def sadd(self, k, *v):
        self.sets.setdefault(k, set()).update(str(x) for x in v)

    async def srem(self, k, *v):
        self.sets.get(k, set()).difference_update(str(x) for x in v)

    async def smembers(self, k):
        return set(self.sets.get(k, set()))

    async def expire(self, k, t):
        return True


class FakeIDB:
    """В памяти: открытый инцидент один на (provider, model); подписки по selected_model."""
    def __init__(self, users):
        self.rows, self.users = [], users     # users: {uid: selected_model}
        self.audience_calls = []

    def _open(self, p, m):
        return next((r for r in self.rows if r["provider"] == p and r["model"] == m and not r["resolved_at"]), None)

    async def open(self, p, m, comment):
        r = self._open(p, m)
        if r:
            return dict(r), False
        r = {"id": len(self.rows) + 1, "provider": p, "model": m, "comment": comment,
             "started_at": dt.datetime(2026, 12, 28, tzinfo=dt.timezone.utc), "resolved_at": None, "resolution": None}
        self.rows.append(r)
        return dict(r), True

    async def close(self, p, m, resolution):
        r = self._open(p, m)
        if not r:
            return None
        r.update(resolved_at="now", resolution=resolution)
        return dict(r)

    async def close_models(self, p, resolution):
        out = []
        for r in self.rows:
            if r["provider"] == p and r["model"] and not r["resolved_at"]:
                r.update(resolved_at="now", resolution=resolution)
                out.append({"id": r["id"], "model": r["model"]})
        return out

    async def audience(self, everyone, setting_key, user_ids):
        self.audience_calls.append((everyone, setting_key, sorted(user_ids)))
        return [{"user_id": u, "endpoint": f"https://push/{u}", "p256dh": "k", "auth": "a"}
                for u, sel in self.users.items() if everyone or sel == setting_key or u in user_ids]


class FakePushDB:
    async def delete_subscription(self, ep):
        pass


def _env():
    sent = []
    sender = PushSender(send_fn=lambda sub, data, vapid: sent.append((sub["user_id"], json.loads(data))))
    idb = FakeIDB({1: "claude", 2: "claude", 3: "gpt"})
    r = FakeRedis()

    async def vapid():
        return "VAPID"

    async def call(**ev):
        res = await mi.handle_event(ev, idb, FakePushDB(), r, sender, vapid)
        sender.join()
        return res
    return call, sent, idb, r


OPUS = dict(provider="cloud.ru", model="designer", label="Claude", setting_key="claude")


def test_model_down_goes_to_users_of_model_once():
    call, sent, idb, r = _env()
    res = asyncio.run(call(action="open", user_id=3, **OPUS))
    assert res["opened"] and res["pushed"] == 3            # 1, 2 выбрали claude; 3 столкнулся со сбоем
    assert sorted(u for u, _ in sent) == [1, 2, 3]
    title = sent[0][1]["title"]
    assert title == "Модель Claude недоступна" and sent[0][1]["tag"] == "model-cloud.ru-designer"
    doc = json.loads(r.kv["model_incident:cloud.ru:designer"])
    assert doc["comment"] == idb.rows[0]["comment"] and "cloud.ru" in doc["comment"]
    assert "model_incident:cloud.ru:designer" in r.sets[mi.OPEN_SET]
    sent.clear()
    res = asyncio.run(call(action="open", user_id=4, **OPUS))   # второй сбой — без повторного push
    assert res == {"opened": False, "id": 1} and sent == []
    assert r.sets["model_incident:cloud.ru:designer:users"] == {"3", "4"}
    assert len(idb.rows) == 1


def test_model_recovery_same_audience_and_cleanup():
    call, sent, idb, r = _env()
    asyncio.run(call(action="open", user_id=3, **OPUS))
    sent.clear()
    res = asyncio.run(call(action="close", resolution="recovered", provider="cloud.ru", model="designer"))
    assert res["closed"] and sorted(u for u, _ in sent) == [1, 2, 3]
    assert sent[0][1]["title"] == "Модель Claude снова работает"
    assert sent[0][1]["tag"] == "model-cloud.ru-designer"
    assert "model_incident:cloud.ru:designer" not in r.kv and not r.sets[mi.OPEN_SET]
    assert idb.rows[0]["resolution"] == "recovered"


def test_provider_down_goes_to_everyone_with_single_text():
    call, sent, idb, r = _env()
    asyncio.run(call(action="open", user_id=3, **OPUS))
    sent.clear()
    res = asyncio.run(call(action="open", provider="cloud.ru", model=None, user_id=2))
    assert res["opened"] and sorted(u for u, _ in sent) == [1, 2, 3]
    p = sent[0][1]
    assert p["title"] == "Модели cloud.ru недоступны" and "Claude" not in p["body"]
    assert p["tag"] == "model-cloud.ru-all"
    assert idb.rows[0]["resolution"] == "merged"           # инцидент Opus поглощён
    assert r.sets[mi.OPEN_SET] == {"model_incident:cloud.ru:*"}
    assert json.loads(r.kv["model_incident:cloud.ru:*"])["comment"] == p["body"]
    assert idb.audience_calls[-1][0] is True


def test_expired_closes_without_push():
    call, sent, idb, r = _env()
    asyncio.run(call(action="open", provider="cloud.ru", model=None))
    sent.clear()
    res = asyncio.run(call(action="close", resolution="expired", provider="cloud.ru", model=None))
    assert res == {"closed": True, "id": 1, "pushed": 0} and sent == []
    assert idb.rows[0]["resolution"] == "expired"


def test_lost_redis_key_is_restored_for_open_incident():
    call, sent, idb, r = _env()
    asyncio.run(call(action="open", **OPUS))
    r.kv.clear(); r.sets.clear()
    sent.clear()
    res = asyncio.run(call(action="open", **OPUS))
    assert res["opened"] is False and sent == []
    assert "model_incident:cloud.ru:designer" in r.kv and r.sets[mi.OPEN_SET]


def test_bad_event_rejected():
    call, *_ = _env()
    import pytest
    with pytest.raises(ValueError):
        asyncio.run(call(action="boom", provider="cloud.ru"))
