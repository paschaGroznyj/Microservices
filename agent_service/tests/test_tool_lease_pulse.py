"""Пульс аренды agent:running во время долгих инструментов."""
import asyncio
import contextvars
import types
from unittest.mock import AsyncMock

import pytest

from app.agent import event_loop as el


def _fake_self(target="main", chat_id="chat-1"):
    ctx = contextvars.ContextVar("ctx")
    ctx.set({"chat_id": chat_id, "gateway_target": target})
    client = types.SimpleNamespace(post=AsyncMock())
    s = types.SimpleNamespace(_request_ctx=ctx, _gateway_target=target)
    s._ctx_get = lambda k, d=None: ctx.get().get(k, d)
    s._resolve_gateway_url = lambda: el.GATEWAY_SIGMA_URL if target == "sigma" else el.GATEWAY_URL
    s._get_http_client = AsyncMock(return_value=client)
    return s, client


@pytest.mark.parametrize("target,base", [("main", el.GATEWAY_URL), ("sigma", el.GATEWAY_SIGMA_URL)])
def test_pulse_posts_while_tool_runs(target, base):
    s, client = _fake_self(target)

    async def scenario():
        task = asyncio.create_task(el.HarnessAgent._lease_pulse(s, "req-1", interval=0.01))
        await asyncio.sleep(0.08)  # «инструмент» идёт дольше нескольких периодов
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        n = client.post.await_count
        await asyncio.sleep(0.05)
        assert client.post.await_count == n  # после отмены пульс молчит
        return n

    n = asyncio.run(scenario())
    assert n >= 3
    call = client.post.await_args_list[0]
    assert call.args[0] == f"{base}/internal/bot_lease"
    assert call.kwargs["json"] == {"request_id": "req-1", "chat_id": "chat-1"}


def test_pulse_survives_gateway_errors():
    s, client = _fake_self()
    client.post.side_effect = RuntimeError("gateway down")

    async def scenario():
        task = asyncio.create_task(el.HarnessAgent._lease_pulse(s, "r", interval=0.01))
        await asyncio.sleep(0.05)
        assert not task.done()
        task.cancel()

    asyncio.run(scenario())
    assert client.post.await_count >= 2


@pytest.mark.parametrize("target", ["telegram", "max"])
def test_no_pulse_for_non_web(target):
    s, client = _fake_self(target)

    async def scenario():
        await asyncio.wait_for(el.HarnessAgent._lease_pulse(s, "r", interval=0.01), 1)

    asyncio.run(scenario())
    client.post.assert_not_awaited()


def test_pulse_is_wired_around_tool_gather():
    import inspect
    src = inspect.getsource(el)
    i = src.index("_pulse = asyncio.create_task(self._lease_pulse(request_id))")
    j = src.index("_pulse.cancel()", i)
    assert "asyncio.gather(" in src[i:j] and "finally:" in src[i:j]
    assert el.TOOL_LEASE_PULSE_SECONDS < 900
