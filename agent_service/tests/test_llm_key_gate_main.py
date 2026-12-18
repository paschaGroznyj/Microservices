"""handle_message: без ключа моделей — заглушка в чат, process_query не вызывается."""
import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import logging

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # пакет app.*
_root = logging.getLogger()
_handlers, _level = list(_root.handlers), _root.level
import main  # noqa: E402
# импорт main настраивает логирование (JSONL-хендлер на root) — не оставляем его другим тестам
for _h in list(_root.handlers):
    if _h not in _handlers:
        _root.removeHandler(_h)
_root.setLevel(_level)
from agent.core import llm_key_gate as gate  # noqa: E402


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_KEY_MESSAGES_FILE", str(tmp_path / "absent.json"))
    agent = SimpleNamespace(process_query=AsyncMock(return_value={"message": "ответ агента"}),
                            _send_flow=AsyncMock(), AGENT_MODELS={})
    llmodel = SimpleNamespace(process_query=AsyncMock(return_value={"message": "ответ модели"}))
    monkeypatch.setattr(main, "agent", agent)
    monkeypatch.setattr(main, "_agent", agent)
    monkeypatch.setattr(main, "llmodel", llmodel)
    monkeypatch.setattr(main.db, "get_selected_skills_for_user", AsyncMock(return_value=[]), raising=False)
    prod = SimpleNamespace(send_and_wait=AsyncMock())
    seen = {}

    def use(g):
        async def fake(db, **kw):
            seen.update(kw)
            return g
        monkeypatch.setattr(main, "check_llm_key", fake)
    return SimpleNamespace(agent=agent, llmodel=llmodel, prod=prod, use=use, seen=seen)


def _sent(prod):
    return [c.kwargs["value"] for c in prod.send_and_wait.await_args_list]


def _web(**kw):
    return {"user_id": 5, "chat_id": "c1", "message": "привет", "request_id": "r1",
            "gateway_target": "main", "agent_model": "coder", **kw}


def test_blocked_web_sends_stub(env):
    env.use(gate.KeyGate({}, None, True, "web", gate.NO_LLM_KEY_MSG_WEB))
    asyncio.run(main.handle_message(_web(loop=True), env.prod))
    env.agent.process_query.assert_not_awaited()
    msg = _sent(env.prod)[-1]
    assert msg["message"] == gate.NO_LLM_KEY_MSG_WEB and msg["is_from_bot"] and msg["loop"] is False


def test_new_user_passes_to_agent(env):
    """Новичок: гейт не блокирует, общий ключ из env, запрос уходит в process_query."""
    env.use(gate.KeyGate({"user_id": 5}, None, False, "onboarding", None, is_new_user=True))
    asyncio.run(main.handle_message(_web(loop=True), env.prod))
    env.agent.process_query.assert_awaited_once()


def test_blocked_model_mode(env):
    env.use(gate.KeyGate({}, None, True, "web", gate.NO_LLM_KEY_MSG_WEB))
    asyncio.run(main.handle_message(_web(type_query="model"), env.prod))
    env.llmodel.process_query.assert_not_awaited()
    assert _sent(env.prod)[-1]["message"] == gate.NO_LLM_KEY_MSG_WEB


def test_blocked_telegram_goes_to_chat(env):
    env.use(gate.KeyGate({}, None, True, "messenger", gate.NO_LLM_KEY_MSG_MESSENGER))
    asyncio.run(main.handle_message({"user_id": 123, "chat_id": "tg-sess", "message": "hi",
                                     "gateway_target": "telegram", "tg_chat_id": "123",
                                     "username": "u"}, env.prod))
    env.agent.process_query.assert_not_awaited()
    msg = _sent(env.prod)[-1]
    assert msg["message"] == gate.NO_LLM_KEY_MSG_MESSENGER and msg["tg_chat_id"] == "123"
    assert env.seen["is_telegram"] and env.seen["tg_chat_id"] == "123" and not env.seen["initiated"]


def test_max_trigger_passes_owner(env):
    env.use(gate.KeyGate({}, None, True, "messenger", gate.NO_LLM_KEY_MSG_MESSENGER))
    owner = {"user_id": 5, "source": "web", "trigger_id": 3}
    asyncio.run(main.handle_message({"user_id": 0, "chat_id": "max-sess", "message": "",
                                     "gateway_target": "max", "max_chat_id": "42", "initiated": True,
                                     "slot": "poke", "trigger_owner": owner}, env.prod))
    env.agent.process_query.assert_not_awaited()
    assert env.seen["initiated"] and env.seen["trigger_owner"] == owner and env.seen["is_max"]


def test_allowed_runs_agent(env):
    env.use(gate.KeyGate({}, None, False, "user"))
    asyncio.run(main.handle_message(_web(), env.prod))
    env.agent.process_query.assert_awaited_once()
    assert _sent(env.prod)[-1]["message"] == "ответ агента"


def test_trial_n_requests_then_stub_in_main(env, monkeypatch):
    """Exercise the real gate from handle_message: 3 admissions, fourth no process_query."""
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_KEY", "1")
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_REQUESTS", "3")
    monkeypatch.setenv("REQUIRE_USER_LLM_KEY", "1")
    monkeypatch.setattr(gate, "resolve_cloud_llm_key", AsyncMock(return_value=None))
    monkeypatch.setattr(gate, "_model_needs_user_key", lambda *a: True)
    pool = SimpleNamespace(fetchval=AsyncMock(side_effect=[1, 2, 3, None]))
    monkeypatch.setattr(main.db, "pool", pool)
    monkeypatch.setattr(main, "check_llm_key", gate.check_llm_key)
    for i in range(4):
        asyncio.run(main.handle_message(_web(request_id=f"trial-{i}"), env.prod))
    assert env.agent.process_query.await_count == 3
    assert _sent(env.prod)[-1]["message"] == gate.NO_LLM_KEY_MSG_WEB
    assert pool.fetchval.await_count == 4


def test_automated_web_request_disables_trial(env):
    env.use(gate.KeyGate({}, None, True, "web", gate.NO_LLM_KEY_MSG_WEB))
    asyncio.run(main.handle_message(_web(initiated=True), env.prod))
    assert env.seen["allow_onboarding_trial"] is False
    env.agent.process_query.assert_not_awaited()
