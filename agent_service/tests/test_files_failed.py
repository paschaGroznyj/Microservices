"""main.handle_message: вложения, которые фронт не смог залить (files_failed)."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT.parent), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

main = pytest.importorskip("main")


class FakeAgent:
    def __init__(self):
        self.calls = []

    async def process_query(self, **kw):
        self.calls.append(kw)
        return "ok"

    def pop_stopped_run(self, request_id):
        return None

    async def _send_flow(self, *a, **kw):
        return None


class FakeProd:
    async def send_and_wait(self, topic, value):
        return None


@pytest.fixture
def fake(monkeypatch):
    from agent.core.llm_key_gate import KeyGate
    agent = FakeAgent()
    monkeypatch.setattr(main, "agent", agent)
    monkeypatch.setattr(main, "_agent", agent, raising=False)
    monkeypatch.setattr(main, "check_llm_key", AsyncMock(return_value=KeyGate({}, None, False, "user")))
    db = MagicMock(name="db")
    db.get_selected_skills_for_user = AsyncMock(return_value=[])
    db.increment_skills_uses = AsyncMock()
    monkeypatch.setattr(main, "db", db, raising=False)
    monkeypatch.setattr(main, "_attach_ws_diff", AsyncMock())
    waited = AsyncMock(return_value=("", []))
    monkeypatch.setattr(main, "wait_for_files", waited)
    agent.waited = waited
    return agent


def _run(payload):
    asyncio.run(asyncio.wait_for(main.handle_message(payload, FakeProd()), 10))


def _payload(**kw):
    p = {"chat_id": "c1", "user_id": 56, "message": "глянь скан", "request_id": "r1",
         "message_id": "m1", "type_query": "agent", "gateway_target": "main"}
    p.update(kw)
    return p


def _query_text(agent):
    assert agent.calls, "process_query не вызван"
    return " ".join(v for v in agent.calls[0].values() if isinstance(v, str))


def test_failed_files_reach_agent_without_waiting(fake):
    _run(_payload(has_files=False, files_failed=["scan.png", "act.pdf"]))
    text = _query_text(fake)
    assert "глянь скан" in text
    assert "[ВЛОЖЕНИЯ НЕ ДОШЛИ]" in text and "scan.png, act.pdf" in text
    fake.waited.assert_not_called()


def test_no_note_when_files_ok(fake):
    _run(_payload(has_files=True))
    assert "[ВЛОЖЕНИЯ НЕ ДОШЛИ]" not in _query_text(fake)
    fake.waited.assert_awaited_once()
