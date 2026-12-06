"""/tg/task_status и /tg/task_wake: одно сообщение на задачу, правки, побудка как «Думаю...»."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def tgbot(bot, fake_redis, monkeypatch):
    store = {}

    async def _get(k):
        return store.get(k)

    async def _set(k, v, ex=None):
        store[k] = v
        return True
    fake_redis.get.side_effect = _get
    fake_redis.set.side_effect = _set
    tg = MagicMock()
    ids = iter(range(100, 200))
    tg.send_message = AsyncMock(side_effect=lambda **kw: SimpleNamespace(message_id=next(ids)))
    tg.edit_message_text = AsyncMock()
    monkeypatch.setattr(bot, "_bot_app", SimpleNamespace(bot=tg))
    monkeypatch.setattr(bot, "TG_TASK_EDIT_S", 5.0)
    monkeypatch.setattr(bot, "_task_last", {})
    monkeypatch.setattr(bot, "_task_locks", {})
    monkeypatch.setattr(bot, "_thinking_messages", {})
    bot._store = store
    return bot, tg


def req(bot, **kw):
    base = {"chat_id": -100, "task_id": "t1", "label": "Рендер ролика", "status": "pending"}
    base.update(kw)
    return bot.TaskStatusRequest(**base)


def test_render_statuses(bot):
    assert bot.render_task_status(req(bot)) == "⏳ Задача «Рендер ролика» поставлена на исполнение"
    t = bot.render_task_status(req(bot, status="running", elapsed_ms=65000,
                                   stages=[{"title": "Сбор", "status": "done"},
                                           {"title": "Монтаж", "status": "active"},
                                           {"title": "Экспорт", "status": "pending"}],
                                   progress={"percent": 40, "text": "кадр 120"}))
    assert "Этап 2/3: Монтаж" in t and "40% · кадр 120" in t and "1 мин 5 с" in t
    assert "за 3 мин" in bot.render_task_status(req(bot, status="completed", elapsed_ms=180000))
    f = bot.render_task_status(req(bot, status="failed", error="<boom>", awaiting_user=True))
    assert "&lt;boom&gt;" in f and "Напишите мне" in f
    assert bot.render_task_status(req(bot, label="<b>x</b>")).count("&lt;b&gt;") == 1


def test_first_event_sends_then_edits_same_message(tgbot):
    bot, tg = tgbot
    assert run(bot.tg_task_status(req(bot)))["message_id"] == 100
    tg.send_message.assert_awaited_once()
    assert tg.send_message.await_args.kwargs["disable_notification"] is True
    assert bot._store["tg:task:-100:t1"] == "100"
    # прогресс сразу после создания режется троттлингом, итог — нет
    assert run(bot.tg_task_status(req(bot, status="running")))["skipped"] == "throttle"
    out = run(bot.tg_task_status(req(bot, status="completed", elapsed_ms=4000)))
    assert out == {"ok": True, "message_id": 100}
    assert tg.edit_message_text.await_args.kwargs["message_id"] == 100
    assert tg.send_message.await_count == 1
    assert bot._task_last == {} and bot._task_locks == {}


def test_progress_edit_after_interval(tgbot, monkeypatch):
    bot, tg = tgbot
    clock = [1000.0]
    monkeypatch.setattr(bot.time, "monotonic", lambda: clock[0])
    run(bot.tg_task_status(req(bot)))
    clock[0] += 6
    assert run(bot.tg_task_status(req(bot, status="running")))["message_id"] == 100
    clock[0] += 6
    assert run(bot.tg_task_status(req(bot, status="running")))["skipped"] == "same"
    assert tg.edit_message_text.await_count == 1


def test_final_edit_failure_sends_new(tgbot):
    bot, tg = tgbot
    bot._store["tg:task:-100:t1"] = "55"
    tg.edit_message_text.side_effect = RuntimeError("Message to edit not found")
    out = run(bot.tg_task_status(req(bot, status="failed")))
    assert out["message_id"] == 100 and tg.send_message.await_count == 1


def test_not_modified_is_ok(tgbot):
    bot, tg = tgbot
    bot._store["tg:task:-100:t1"] = "55"
    tg.edit_message_text.side_effect = RuntimeError("Message is not modified")
    assert run(bot.tg_task_status(req(bot, status="running")))["skipped"] == "same"
    tg.send_message.assert_not_awaited()


def test_wake_registers_thinking(tgbot):
    bot, tg = tgbot
    out = run(bot.tg_task_wake(bot.TaskWakeRequest(chat_id=-100, labels=["Рендер"])))
    assert out["message_id"] == 100 and bot._thinking_messages[-100] == 100
    assert "Проверяю результат задачи «Рендер»" in tg.send_message.await_args.kwargs["text"]
    # плашка уже есть — вторую не шлём
    assert run(bot.tg_task_wake(bot.TaskWakeRequest(chat_id=-100)))["skipped"]
    assert tg.send_message.await_count == 1
