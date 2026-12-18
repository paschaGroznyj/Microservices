"""main.handle_message: при отмене хода stop-сообщение несёт частичный итог агента в Kafka."""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aiokafka.errors import MessageSizeTooLargeError  # noqa: E402

main = pytest.importorskip("main")


class FakeAgent:
    def __init__(self, partial):
        self.partial = partial
        self.started = asyncio.Event()
        self.popped = []

    async def process_query(self, **kw):
        self.started.set()
        await asyncio.Event().wait()

    def pop_stopped_run(self, request_id):
        self.popped.append(request_id)
        return self.partial

    async def _send_flow(self, *a, **kw):
        return None


class FakeProd:
    def __init__(self, too_large_first=False):
        self.sent = []
        self.too_large_first = too_large_first

    async def send_and_wait(self, topic, value=None, **kw):
        if self.too_large_first and not self.sent:
            self.sent.append(("rejected", dict(value)))
            raise MessageSizeTooLargeError()
        self.sent.append((topic, dict(value)))


PARTIAL = {
    "agent_steps": 3,
    "tool_calls": [{"step": 1, "name": "execute_shell_commands", "ok": False, "stopped": True}],
    "tool_trace": "execute_shell_commands(du -sh) → …",
    "tokens_usage": {"input_tokens": 10, "output_tokens": 2, "stopped": True},
    "agent_model": "deepseek",
}


def _run(monkeypatch, prod, partial=PARTIAL):
    fake = FakeAgent(partial)
    monkeypatch.setattr(main, "agent", fake)
    monkeypatch.setattr(main, "_agent", fake, raising=False)
    from unittest.mock import AsyncMock, MagicMock
    from agent.core.llm_key_gate import KeyGate
    # Stop tests start an admitted run; key admission is covered separately.
    # Never consult real secrets/onboarding DB in this unit test.
    monkeypatch.setattr(main, "check_llm_key", AsyncMock(return_value=KeyGate({}, None, False, "user")))
    db = MagicMock(name="db")
    db.get_selected_skills_for_user = AsyncMock(return_value=[])
    db.increment_skills_uses = AsyncMock()
    monkeypatch.setattr(main, "db", db, raising=False)
    attached = []

    async def _attach(rid, mid):
        attached.append((rid, mid))
    monkeypatch.setattr(main, "_attach_ws_diff", _attach)

    async def scenario():
        task = asyncio.create_task(main.handle_message(
            {"chat_id": "c1", "user_id": 56, "message": "hi", "request_id": "r-stop",
             "type_query": "agent", "gateway_target": "main"}, prod))
        await asyncio.wait_for(fake.started.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    return fake, attached


def test_stop_message_carries_partial_run(monkeypatch):
    prod = FakeProd()
    fake, attached = _run(monkeypatch, prod)
    assert fake.popped == ["r-stop"]
    stops = [v for t, v in prod.sent if t == "chat-messages" and v.get("action") == "stopped"]
    assert len(stops) == 1
    msg = stops[0]
    assert msg["message"].startswith("Остановлено")
    assert msg["request_id"] == "r-stop"
    assert msg["tool_calls"] == PARTIAL["tool_calls"]
    assert msg["tool_trace"] == PARTIAL["tool_trace"]
    assert msg["agent_steps"] == 3 and msg["tokens_usage"]["stopped"] is True
    assert attached == [("r-stop", msg["message_id"])]


def test_stop_message_without_trace_when_too_large(monkeypatch):
    prod = FakeProd(too_large_first=True)
    _run(monkeypatch, prod)
    (_, rejected), (topic, sent) = prod.sent
    assert "tool_calls" in rejected
    assert topic == "chat-messages" and sent["action"] == "stopped"
    assert "tool_calls" not in sent and "tool_trace" not in sent
    assert sent["tokens_usage"]["stopped"] is True


def test_stop_message_without_partial(monkeypatch):
    prod = FakeProd()
    _run(monkeypatch, prod, partial=None)
    (topic, sent), = [s for s in prod.sent if s[1].get("action") == "stopped"]
    assert "tool_calls" not in sent and sent["request_id"] == "r-stop"
