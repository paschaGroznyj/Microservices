"""/max/task_status и /max/task_wake: одно сообщение на задачу, правки, побудка как «Думаю...»."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mx(monkeypatch):
    from app import bot
    store = {}

    async def _get(k):
        return store.get(k)

    async def _set(k, v, ex=None):
        store[k] = v
        return True
    r = MagicMock()
    r.get = AsyncMock(side_effect=_get)
    r.set = AsyncMock(side_effect=_set)
    monkeypatch.setattr(bot, "get_redis", AsyncMock(return_value=r))
    cl = MagicMock()
    ids = iter(range(100, 200))
    cl.send_message = AsyncMock(side_effect=lambda **kw: {"message": {"body": {"mid": f"mid.{next(ids)}"}}})
    cl.edit_message = AsyncMock()
    monkeypatch.setattr(bot, "client", cl)
    monkeypatch.setattr(bot, "MAX_TASK_EDIT_S", 5.0)
    monkeypatch.setattr(bot, "_task_last", {})
    monkeypatch.setattr(bot, "_task_locks", {})
    monkeypatch.setattr(bot, "_thinking_messages", {})
    bot._store = store
    return bot, cl


def req(bot, **kw):
    base = {"chat_id": -70011, "task_id": "t1", "label": "Рендер ролика", "status": "pending"}
    base.update(kw)
    return bot.TaskStatusRequest(**base)


def test_render_matches_tg(mx):
    bot, _ = mx
    assert bot.render_task_status(req(bot)) == "⏳ Задача «Рендер ролика» поставлена на исполнение"
    f = bot.render_task_status(req(bot, status="failed", error="<boom>", awaiting_user=True))
    assert "&lt;boom&gt;" in f and "Напишите мне" in f
    assert "за 3 мин" in bot.render_task_status(req(bot, status="completed", elapsed_ms=180000))


def test_first_event_sends_silently_then_final_edits(mx):
    bot, cl = mx
    assert run(bot.max_task_status(req(bot)))["message_id"] == "mid.100"
    kw = cl.send_message.await_args.kwargs
    assert kw["notify"] is False and kw["fmt"] == "html" and kw["chat_id"] == -70011
    assert bot._store["max:task:-70011:t1"] == "mid.100"
    assert run(bot.max_task_status(req(bot, status="running")))["skipped"] == "throttle"
    out = run(bot.max_task_status(req(bot, status="completed", elapsed_ms=4000)))
    assert out == {"ok": True, "message_id": "mid.100"}
    assert cl.edit_message.await_args.args[0] == "mid.100"
    assert cl.send_message.await_count == 1
    assert bot._task_last == {} and bot._task_locks == {}


def test_progress_edit_after_interval(mx, monkeypatch):
    bot, cl = mx
    clock = [1000.0]
    monkeypatch.setattr(bot.time, "monotonic", lambda: clock[0])
    run(bot.max_task_status(req(bot)))
    clock[0] += 6
    assert run(bot.max_task_status(req(bot, status="running")))["message_id"] == "mid.100"
    clock[0] += 6
    assert run(bot.max_task_status(req(bot, status="running")))["skipped"] == "same"
    assert cl.edit_message.await_count == 1


def test_final_edit_failure_sends_new(mx):
    bot, cl = mx
    bot._store["max:task:-70011:t1"] = "mid.old"
    cl.edit_message.side_effect = RuntimeError("message not found")
    out = run(bot.max_task_status(req(bot, status="failed")))
    assert out["message_id"] == "mid.100" and cl.send_message.await_count == 1


def test_progress_edit_failure_does_not_send_new(mx):
    bot, cl = mx
    bot._store["max:task:-70011:t1"] = "mid.old"
    cl.edit_message.side_effect = RuntimeError("boom")
    assert run(bot.max_task_status(req(bot, status="running")))["ok"] is False
    cl.send_message.assert_not_awaited()


def test_wake_registers_thinking(mx):
    bot, cl = mx
    out = run(bot.max_task_wake(bot.TaskWakeRequest(chat_id=-70011, labels=["Рендер"])))
    assert out["message_id"] == "mid.100" and bot._thinking_messages[-70011] == "mid.100"
    assert "Проверяю результат задачи «Рендер»" in cl.send_message.await_args.kwargs["text"]
    assert run(bot.max_task_wake(bot.TaskWakeRequest(chat_id=-70011)))["skipped"]
    assert cl.send_message.await_count == 1
