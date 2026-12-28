"""endpoint_consumer: финал старого хода (superseded) не снимает флаг нового хода и не шлёт push."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app import endpoint_consumer as ec


class _Redis:
    def __init__(self, kv=None):
        self.kv = dict(kv or {})
        self.lists = {}

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)
        self.lists.pop(k, None)

    async def lrange(self, k, a, b):
        return self.lists.get(k, [])[a:] if self.lists.get(k) else []

    async def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)
        return len(self.lists[k])

    async def expire(self, *a):
        return True

    async def ltrim(self, *a):
        return True


class _DB:
    pool = None

    async def add_message(self, **kw):
        return {"id": 1}


def _consumer(redis):
    c = ec.DBConsumer.__new__(ec.DBConsumer)
    c.db = _DB()
    c.redis = redis
    c.dlq = None
    c.pushed = []
    c.flows = []
    c.delivered = []

    async def _deliver(chat_id, payload, url):
        c.delivered.append(payload)

    async def _push(payload):
        c.pushed.append(payload)

    async def _flow_store(chat_id, rid, flow):
        c.flows.append((rid, flow))

    async def _noop(*a, **k):
        return None
    c.send_to_main_service = _deliver
    c._maybe_push = _push
    c._flow_store = _flow_store
    c._send_flow = _noop
    c.gateway_urls = {"main": "http://x", "sigma": "http://y"}
    return c


def _rec(payload):
    return SimpleNamespace(topic="chat-messages", partition=0, offset=1,
                           value=json.dumps(payload).encode(), key=None)


def _bot(rid, **kw):
    p = {"user_id": -1, "chat_id": "c1", "message": "x", "message_id": f"m-{rid}",
         "is_from_bot": True, "gateway_target": "main", "request_id": rid}
    p.update(kw)
    return p


def test_stale_final_keeps_new_run_flag():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r-new"})})
    c = _consumer(r)
    assert asyncio.run(c._handle_record(_rec(_bot("r-old", action="stopped", superseded=True)))) is True
    assert json.loads(r.kv["agent:running:c1"])["request_id"] == "r-new"
    assert c.flows == [] and c.pushed == []
    assert c.delivered and c.delivered[0]["superseded"] is True


def test_own_final_clears_flag_and_pushes():
    r = _Redis({"agent:running:c1": json.dumps({"request_id": "r1"})})
    c = _consumer(r)
    assert asyncio.run(c._handle_record(_rec(_bot("r1")))) is True
    assert "agent:running:c1" not in r.kv
    assert c.flows == [("r1", {"ev": "done"})]
    assert len(c.pushed) == 1
