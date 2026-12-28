"""Админская рассылка push: заглушки без отправки, синхронная отправка одному, dry-run/confirm для всех."""
import asyncio
import json

import pytest

from app import admin_push as ap
from app.push_sender import PushSender


class FakeRedis:
    def __init__(self):
        self.kv = {}

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True


class FakeDB:
    def __init__(self, settings=None, subs=None):
        self.settings = settings or {}          # uid -> notify_enabled
        self.subs = subs or []                  # dict(user_id, gw, endpoint, p256dh, auth)
        self.deleted = []

    async def user_push_status(self, uid):
        return self.settings.get(uid)

    async def list_user_subscriptions(self, uid):
        return [dict(s) for s in self.subs if s["user_id"] == uid]

    async def list_all_push_recipients(self):
        return [dict(s) for s in self.subs if self.settings.get(s["user_id"])]

    async def delete_subscription(self, ep, user_id=None):
        self.deleted.append(ep)
        self.subs = [s for s in self.subs if s["endpoint"] != ep]
        return 1


def sub(uid, gw="main", n=0):
    return {"user_id": uid, "gw": gw, "endpoint": f"https://fcm/{uid}/{gw}/{n}", "p256dh": "k", "auth": "a"}


class Resp:
    def __init__(self, code):
        self.status_code = code


class PushErr(Exception):
    def __init__(self, code):
        super().__init__(f"push {code}")
        self.response = Resp(code)


def make_sender(fail=None):
    sent = []

    def send(s, data, vapid):
        sent.append((s["endpoint"], json.loads(data)))
        if fail and s["endpoint"] in fail:
            raise PushErr(fail[s["endpoint"]])
        return Resp(201)
    return PushSender(send_fn=send), sent


async def vapid():
    return object()


async def no_vapid():
    return None


def run(raw, db, redis=None, sender=None, vg=vapid):
    sender = sender or make_sender()[0]
    return asyncio.run(ap.handle_send(raw, db, redis if redis is not None else FakeRedis(), sender, vg))


@pytest.mark.parametrize("raw,msg", [
    ({"text": " ", "user_id": 1}, "text"),
    ({"text": "x" * 301, "user_id": 1}, "300"),
    ({"text": "hi", "title": "t" * 81, "user_id": 1}, "80"),
    ({"text": "hi"}, "ровно одно"),
    ({"text": "hi", "user_id": 1, "all_users": True}, "ровно одно"),
    ({"text": "hi", "user_id": -3}, "положительным"),
    ({"text": "hi", "user_id": 1, "url": "https://evil.com"}, "url"),
    ({"text": "hi", "user_id": 1, "url": "//evil.com"}, "url"),
])
def test_validation(raw, msg):
    with pytest.raises(ValueError, match=msg):
        ap.validate(raw)


def test_stubs_before_sending():
    sender, sent = make_sender()
    assert run({"text": "hi", "user_id": 5}, FakeDB(), sender=sender)["status"] == "user_not_found"
    assert run({"text": "hi", "user_id": 5}, FakeDB({5: False}, [sub(5)]), sender=sender)["status"] == "notify_disabled"
    assert run({"text": "hi", "user_id": 5}, FakeDB({5: True}), sender=sender)["status"] == "no_subscriptions"
    assert run({"text": "hi", "user_id": 5}, FakeDB({5: True}, [sub(5)]), sender=sender, vg=no_vapid)["status"] == "vapid_missing"
    assert sent == []


def test_single_user_sync_send_reports_statuses_and_drops_dead():
    db = FakeDB({5: True}, [sub(5, "main"), sub(5, "sigma")])
    sender, sent = make_sender(fail={"https://fcm/5/sigma/0": 410})
    r = run({"text": "Плановые работы в 22:00", "title": "AuGent", "user_id": 5, "actor_user_id": 56}, db, sender=sender)
    assert r["status"] == "sent" and r["delivered"] == 1 and r["subscriptions"] == 2 and r["dead_removed"] == 1
    assert sorted(x["gw"] for x in r["results"]) == ["main", "sigma"]
    assert db.deleted == ["https://fcm/5/sigma/0"]
    payload = sent[0][1]
    assert payload["body"] == "Плановые работы в 22:00" and payload["chat_id"] is None
    assert payload["url"] == "/" and payload["tag"].startswith("admin-")


def test_single_user_all_failed():
    db = FakeDB({5: True}, [sub(5)])
    sender, _ = make_sender(fail={"https://fcm/5/main/0": 500})
    r = run({"text": "hi", "user_id": 5}, db, sender=sender)
    assert r["ok"] is False and r["status"] == "failed" and db.deleted == []


def test_duplicate_blocked_within_ttl():
    db, redis = FakeDB({5: True}, [sub(5)]), FakeRedis()
    sender, sent = make_sender()
    assert run({"text": "hi", "user_id": 5}, db, redis, sender)["status"] == "sent"
    assert run({"text": "hi", "user_id": 5}, db, redis, sender)["status"] == "duplicate"
    assert run({"text": "другой текст", "user_id": 5}, db, redis, sender)["status"] == "sent"
    assert len(sent) == 2


def test_all_users_dry_run_then_confirm():
    db = FakeDB({1: True, 2: True, 3: False}, [sub(1), sub(1, "sigma"), sub(2), sub(3)])
    redis = FakeRedis()
    sender, sent = make_sender()
    r = run({"text": "hi", "all_users": True}, db, redis, sender)
    assert r == {"ok": True, "status": "dry_run", "users": 2, "subscriptions": 3,
                 "by_gw": {"main": 2, "sigma": 1}, "hint": r["hint"]}
    assert sent == [] and redis.kv == {}
    r = run({"text": "hi", "all_users": True, "confirm": True}, db, redis, sender)
    sender.join()
    assert r["status"] == "queued" and r["queued"] == 3 and r["users"] == 2
    assert sorted(e for e, _ in sent) == sorted(s["endpoint"] for s in db.subs if s["user_id"] in (1, 2))
    assert run({"text": "hi", "all_users": True, "confirm": True}, db, redis, sender)["status"] == "duplicate"


def test_all_users_nobody_subscribed():
    assert run({"text": "hi", "all_users": True, "confirm": True}, FakeDB({1: False}, [sub(1)]))["status"] == "no_subscriptions"
