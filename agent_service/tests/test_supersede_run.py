"""main.handle_message: новое сообщение в веб-чат отменяет прежний ход этого чата."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

main = pytest.importorskip("main")


class FakeAgent:
    def __init__(self):
        self.started = {}

    async def process_query(self, **kw):
        rid = kw.get("request_id")
        self.started.setdefault(rid, asyncio.Event()).set()
        await asyncio.Event().wait()

    def pop_stopped_run(self, request_id):
        return None

    async def _send_flow(self, *a, **kw):
        return None


class FakeProd:
    def __init__(self):
        self.sent = []

    async def send_and_wait(self, topic, value):
        self.sent.append((topic, dict(value)))


@pytest.fixture
def env(monkeypatch):
    from agent.core.llm_key_gate import KeyGate
    fake = FakeAgent()
    monkeypatch.setattr(main, "agent", fake)
    monkeypatch.setattr(main, "_agent", fake, raising=False)
    monkeypatch.setattr(main, "check_llm_key", AsyncMock(return_value=KeyGate({}, None, False, "user")))
    db = MagicMock(name="db")
    db.get_selected_skills_for_user = AsyncMock(return_value=[])
    db.increment_skills_uses = AsyncMock()
    monkeypatch.setattr(main, "db", db, raising=False)
    monkeypatch.setattr(main, "_attach_ws_diff", AsyncMock())
    monkeypatch.setattr(main, "chat_runs", {})
    monkeypatch.setattr(main, "superseded_runs", set())
    main.active_tasks.clear()
    yield fake
    main.active_tasks.clear()


def _payload(rid, chat="c1", **kw):
    p = {"chat_id": chat, "user_id": 56, "message": "hi", "request_id": rid,
         "type_query": "agent", "gateway_target": "main"}
    p.update(kw)
    return p


async def _start(fake, prod, payload):
    task = asyncio.create_task(main.handle_message(payload, prod))
    ev = fake.started.setdefault(payload["request_id"], asyncio.Event())
    await asyncio.wait_for(ev.wait(), 10)
    return task


async def _finish(*tasks):
    for t in tasks:
        if not t.done():
            t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _stops(prod):
    return [v for t, v in prod.sent if t == "chat-messages" and v.get("action") == "stopped"]


def test_new_message_cancels_previous_run(env):
    prod = FakeProd()

    async def scenario():
        old = await _start(env, prod, _payload("r-old"))
        new = await _start(env, prod, _payload("r-new"))
        await asyncio.sleep(0.05)
        assert old.done() and old.cancelled()
        assert not new.done()
        assert main.chat_runs["c1"] == "r-new"
        (stop,) = _stops(prod)
        assert stop["request_id"] == "r-old"
        assert stop["superseded"] is True
        assert stop["message"].startswith("Прервано")
        await _finish(new)
        # Отмена нового хода стоп-кнопкой: обычное stop-сообщение без superseded.
        last = _stops(prod)[-1]
        assert last["request_id"] == "r-new" and "superseded" not in last
        assert "c1" not in main.chat_runs and not main.superseded_runs

    asyncio.run(scenario())


def test_other_chat_is_not_cancelled(env):
    prod = FakeProd()

    async def scenario():
        a = await _start(env, prod, _payload("r-a", chat="c1"))
        b = await _start(env, prod, _payload("r-b", chat="c2"))
        await asyncio.sleep(0.05)
        assert not a.done() and not b.done()
        assert _stops(prod) == []
        await _finish(a, b)

    asyncio.run(scenario())


@pytest.mark.parametrize("extra", [
    {"gateway_target": "telegram", "tg_chat_id": 1},
    {"gateway_target": "max", "max_chat_id": 1},
])
def test_messengers_keep_previous_run(env, extra):
    prod = FakeProd()

    async def scenario():
        a = await _start(env, prod, _payload("r-a", **extra))
        b = await _start(env, prod, _payload("r-b", **extra))
        await asyncio.sleep(0.05)
        assert not a.done() and not b.done()
        await _finish(a, b)

    asyncio.run(scenario())


def test_supersede_helper_ignores_same_and_finished(env):
    async def scenario():
        assert main.supersede_chat_run("c1", "r1") is None
        t = asyncio.create_task(asyncio.sleep(0))
        await t
        main.active_tasks["r1"] = t
        main.chat_runs["c1"] = "r1"
        assert main.supersede_chat_run("c1", "r2") is None   # ход уже завершён
        assert main.supersede_chat_run("c1", "r1") is None   # тот же ход
        assert main.supersede_chat_run(None, "r2") is None
        assert not main.superseded_runs

    asyncio.run(scenario())
