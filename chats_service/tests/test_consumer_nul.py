"""endpoint_consumer: U+0000 из выводов тулов не роняет запись, а отказ в DLQ снимает ход."""
import asyncio
import json
from types import SimpleNamespace

import asyncpg
import pytest

from app import endpoint_consumer as ec


def _rec(payload, offset=7):
    return SimpleNamespace(topic="chat-messages", partition=1, offset=offset,
                           value=json.dumps(payload).encode(), key=None)


class _Redis:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.deleted = []

    async def get(self, key):
        return self.data.get(key)

    async def delete(self, key):
        self.deleted.append(key)
        self.data.pop(key, None)


class _Prod:
    def __init__(self):
        self.sent = []

    def send(self, topic, value, key, headers):
        self.sent.append(topic)
        return SimpleNamespace(get=lambda timeout=None: None)


def _consumer(add_message, redis=None):
    c = ec.DBConsumer.__new__(ec.DBConsumer)
    c.db = SimpleNamespace(pool=None, add_message=add_message)
    c.redis = redis
    c.dlq = _Prod()
    c.flows = []
    c.delivered = []

    async def _flow(payload, ev, **data):
        c.flows.append((ev, data))

    async def _after(*a, **k):
        c.delivered.append(a)
    c._send_flow = _flow
    c.send_to_main_service = _after
    c._maybe_push = _after
    c.gateway_urls = {"main": "http://x", "sigma": "http://y"}
    return c


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    async def _sleep(s):
        return None
    monkeypatch.setattr(ec.asyncio, "sleep", _sleep)


BOT = {
    "user_id": 56, "chat_id": "c1", "message_id": "m1", "is_from_bot": True,
    "request_id": "r1", "message": "ok\x00",
    "tool_trace": "stdout:\n \x00N\x00A\x00M\x00E\x00",
    "tool_calls": [{"name": "run_on_device", "result": {"out\x00": ["a\x00b"]}}],
}


def test_strip_nul_recursive():
    assert ec._strip_nul({"a\x00": ["x\x00y", {"k": "\x00"}], "n": 1, "z": None}) == \
        {"a": ["xy", {"k": ""}], "n": 1, "z": None}


def test_nul_payload_saved_without_nul():
    got = {}

    async def add_message(**kw):
        got.update(kw)
        return True
    c = _consumer(add_message)
    assert asyncio.run(c._handle_record(_rec(BOT))) is True
    blob = json.dumps(got)
    assert "\\u0000" not in blob
    assert got["tool_trace"] == "stdout:\n NAME"
    assert got["tool_calls"] == [{"name": "run_on_device", "result": {"out": ["ab"]}}]
    assert c.dlq.sent == []
    assert c.delivered  # ответ доставлен в гейтвей


def _bad(**kw):
    async def add_message(**_):
        raise asyncpg.exceptions.UntranslatableCharacterError("unsupported Unicode escape sequence")
    return add_message


def test_dlq_releases_own_run():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r1"})})
    c = _consumer(_bad(), r)
    assert asyncio.run(c._handle_record(_rec(BOT))) is True
    assert c.dlq.sent == [ec.DLQ_TOPIC]
    assert "agent:running:c1" in r.deleted
    assert c.flows == [("done", {"ok": False})]


def test_dlq_keeps_newer_run():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r2"})})
    c = _consumer(_bad(), r)
    assert asyncio.run(c._handle_record(_rec(BOT))) is True
    assert r.deleted == []
    assert "agent:running:c1" in r.data


def test_dlq_loop_clears_loop_flag():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r1"}), "agent:loop:c1": "1"})
    c = _consumer(_bad(), r)
    assert asyncio.run(c._handle_record(_rec({**BOT, "loop": True}))) is True
    assert set(r.deleted) == {"agent:running:c1", "agent:loop:c1"}


def test_dlq_user_message_does_not_touch_run():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r1"})})
    c = _consumer(_bad(), r)
    assert asyncio.run(c._handle_record(_rec({**BOT, "is_from_bot": False}))) is True
    assert r.deleted == [] and c.flows == []


def test_dlq_telegram_not_released():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r1"})})
    c = _consumer(_bad(), r)
    asyncio.run(c._handle_record(_rec({**BOT, "gateway_target": "telegram"})))
    assert r.deleted == []
