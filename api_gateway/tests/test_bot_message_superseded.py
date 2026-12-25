"""/internal/bot_message: финал хода, отменённого новым сообщением, не уходит в живой чат."""
import asyncio
from unittest.mock import AsyncMock

import app as gw


def _call(monkeypatch, message):
    clear = AsyncMock()
    sent = AsyncMock()
    monkeypatch.setattr(gw.run_status, "clear_running", clear)
    monkeypatch.setattr(gw, "broadcast", sent)
    res = asyncio.run(gw.receive_bot_message(gw.BotMessage(chat_id="c1", message=message)))
    return res, clear, sent


def test_superseded_final_is_not_broadcast(monkeypatch):
    res, clear, sent = _call(monkeypatch, {"request_id": "r-old", "action": "stopped",
                                           "superseded": True, "is_from_bot": True})
    assert res == {"ok": True, "superseded": True}
    clear.assert_awaited_once_with("c1", request_id="r-old")
    sent.assert_not_awaited()


def test_regular_final_is_broadcast(monkeypatch):
    msg = {"request_id": "r1", "is_from_bot": True, "message": "ok"}
    _, clear, sent = _call(monkeypatch, msg)
    clear.assert_awaited_once_with("c1", request_id="r1")
    sent.assert_any_await("c1", msg)
