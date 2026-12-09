"""tg_net: долгий keep-alive пула, keep-warm, замеры /start."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import tg_net
from app import bot


def test_build_request_keepalive():
    req = tg_net.build_request(connect_timeout=20.0, read_timeout=60.0)
    pool = req._client._transport._pool
    assert pool._keepalive_expiry == tg_net.TG_KEEPALIVE_SEC == 300
    assert pool._max_connections == 256
    assert req._client.timeout.connect == 20.0 and req._client.timeout.read == 60.0


def test_keep_warm_survives_errors(monkeypatch):
    calls = []

    async def get_me():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("net down")
        if len(calls) == 3:
            raise asyncio.CancelledError

    fake = SimpleNamespace(get_me=get_me)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg_net.keep_warm(fake, interval=0.001))
    assert len(calls) == 3  # ошибка на первом круге не остановила цикл


def test_keep_warm_disabled():
    fake = SimpleNamespace(get_me=AsyncMock())
    asyncio.run(tg_net.keep_warm(fake, interval=0))
    fake.get_me.assert_not_called()


def test_step_timer():
    t = tg_net.StepTimer()
    t.mark("a"); t.mark("b")
    s = t.summary()
    assert s.startswith("a=") and " b=" in s and s.endswith(" ms") and "total=" in s


def test_cmd_start_does_not_wait_log_event(monkeypatch):
    """Журнал /start пишется в фоне: меню уходит, пока log_start_event ещё висит."""
    gate = asyncio.Event()
    order = []

    async def slow_log(*a, **k):
        await gate.wait()
        order.append("log")

    async def reply_menu(message, text, **kw):
        order.append("reply")

    monkeypatch.setattr(bot, "is_allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(bot, "log_start_event", slow_log)
    monkeypatch.setattr(bot, "get_chat_settings", AsyncMock(return_value={"trigger_mode": "orchestrator"}))
    monkeypatch.setattr(bot.menu_ui, "reply_menu", reply_menu)
    monkeypatch.setattr(bot, "_menu_root", lambda s, is_admin=False: None)
    monkeypatch.setattr(bot, "_settings_summary", lambda s: "x")

    upd = SimpleNamespace(
        effective_chat=SimpleNamespace(id=1),
        effective_user=SimpleNamespace(id=2),
        message=SimpleNamespace(date=None),
    )

    async def run():
        await asyncio.wait_for(bot.cmd_start(upd, None), 1)
        assert order == ["reply"]
        gate.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert order == ["reply", "log"]


def test_callback_answer_runs_parallel_with_edit(bot, monkeypatch):
    """answerCallbackQuery и editMessageText идут одновременно, а не друг за другом."""
    from types import SimpleNamespace as NS

    async def slow(*a, **k):
        await asyncio.sleep(0.2)

    async def _allowed(_cid):
        return True

    async def _settings(_cid):
        return {}

    monkeypatch.setattr(bot, "is_allowed", _allowed)
    monkeypatch.setattr(bot, "get_chat_settings", _settings)
    chat = NS(id=100, type="private")
    query = NS(data="tg:menu:root", message=NS(chat=chat), from_user=NS(id=100),
               answer=AsyncMock(side_effect=slow), edit_message_text=AsyncMock(side_effect=slow))
    upd = NS(callback_query=query, effective_chat=chat)

    async def run():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await bot.on_callback(upd, None)
        return loop.time() - t0

    took = asyncio.run(run())
    query.answer.assert_awaited_once()
    query.edit_message_text.assert_awaited_once()
    assert took < 0.35, took


def test_callback_answer_once_and_errors_swallowed():
    calls = []

    async def boom(*a, **k):
        calls.append(a)
        raise RuntimeError("query is too old")

    async def run():
        ans = tg_net.CallbackAnswer(SimpleNamespace(answer=boom))
        await ans("a")
        await ans("b")
        await ans.wait()
        return ans

    ans = asyncio.run(run())
    assert calls == [("a",)] and ans.called and ans.ms is not None


def test_callback_answered_even_if_handler_skips_it(bot, monkeypatch):
    async def _allowed(_cid):
        return True

    monkeypatch.setattr(bot, "is_allowed", _allowed)
    chat = SimpleNamespace(id=100, type="private")
    query = SimpleNamespace(data="tg:unknown:x", message=SimpleNamespace(chat=chat),
                            from_user=SimpleNamespace(id=100), answer=AsyncMock())
    asyncio.run(bot.on_callback(SimpleNamespace(callback_query=query, effective_chat=chat), None))
    query.answer.assert_awaited_once()
