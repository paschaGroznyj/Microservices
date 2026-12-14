"""Гейт личного ключа cloud.ru до запуска агента (agent/core/llm_key_gate.py)."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet

from agent import event_loop as el
from agent.core import agent_provider as ap
from agent.core import llm_key_gate as gate
from agent.core import user_secrets as us

KEY = "Y2xvdWQ" + "Qw" * 20


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("USER_SECRETS_KEYS", Fernet.generate_key().decode())
    monkeypatch.delenv("REQUIRE_USER_LLM_KEY", raising=False)
    monkeypatch.setattr(us, "_fernet", None)
    monkeypatch.setattr(el, "ADMINS_BY_USER_ID", {56})
    monkeypatch.setattr(el, "ADMINS_BY_TG_ID", {777})
    monkeypatch.setattr(el, "ADMINS_BY_MAX_ID", set())


def _enc(uid, name="default"):
    payload = json.dumps({"v": 1, "u": uid, "p": "cloudru", "n": name, "s": KEY})
    return us._f().encrypt(payload.encode()).decode()


class _Conn:
    def __init__(self, chat_row):
        self.chat_row = chat_row

    async def fetchrow(self, sql, *a):
        return self.chat_row


class _Acq:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


def _db(secrets=None, chat_row=None):
    """secrets: {(uid, name): True}; chat_row — строка telegram_chats/max_chats."""
    secrets = secrets or {}
    pool = MagicMock()
    calls = []

    async def fetchrow(sql, uid, provider, name):
        calls.append((uid, provider, name))
        return {"secret_enc": _enc(uid, name)} if (uid, name) in secrets else None

    pool.fetchrow = AsyncMock(side_effect=fetchrow)
    pool.acquire = MagicMock(return_value=_Acq(_Conn(chat_row)))
    return SimpleNamespace(pool=pool, calls=calls)


def run(coro):
    return asyncio.run(coro)


def test_web_with_key_passes():
    db = _db({(5, "default"): True})
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert not g.blocked and g.reason == "user" and g.key.value == KEY


def test_web_without_key_blocked():
    db = _db()
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked and g.reason == "web" and g.message == gate.NO_LLM_KEY_MSG_WEB
    assert db.calls == [(5, "cloudru", "default")]


def test_admin_without_key_uses_shared():
    g = run(gate.check_llm_key(_db(), user_id=56, agent_model="coder"))
    assert not g.blocked and g.reason == "admin" and g.key is None


def test_switch_off(monkeypatch):
    monkeypatch.setenv("REQUIRE_USER_LLM_KEY", "0")
    g = run(gate.check_llm_key(_db(), user_id=5, agent_model="coder"))
    assert not g.blocked and g.reason == "off"


def test_model_without_user_key_not_required(monkeypatch):
    import dataclasses
    spec = ap._REGISTRY.models["coder"]
    monkeypatch.setitem(ap._REGISTRY.models, "coder", dataclasses.replace(spec, user_key_provider=""))
    g = run(gate.check_llm_key(_db(), user_id=5, agent_model="coder"))
    assert not g.blocked and g.reason == "shared_only"


def test_tg_private_uses_chat_key_of_owner():
    db = _db({(5, "tg_123"): True}, chat_row={"chat_type": "private", "added_by_user_id": 5})
    g = run(gate.check_llm_key(db, user_id=123, is_telegram=True, tg_chat_id="123", agent_model="coder"))
    assert not g.blocked and g.reason == "user"
    assert db.calls == [(5, "cloudru", "tg_123")]


def test_tg_private_web_default_not_used():
    # ключ из веб-профиля владельца чат не обслуживает: только tg_<id>
    db = _db({(5, "default"): True}, chat_row={"chat_type": "private", "added_by_user_id": 5})
    g = run(gate.check_llm_key(db, user_id=123, is_telegram=True, tg_chat_id="123", agent_model="coder"))
    assert g.blocked and g.message == gate.NO_LLM_KEY_MSG_MESSENGER


def test_tg_group_blocked_unless_admin():
    db = _db(chat_row={"chat_type": "group", "added_by_user_id": 5})
    g = run(gate.check_llm_key(db, user_id=123, is_telegram=True, tg_chat_id="-100500", agent_model="coder"))
    assert g.blocked and g.reason == "group" and g.message == gate.NO_LLM_KEY_MSG_GROUP
    g = run(gate.check_llm_key(db, user_id=777, is_telegram=True, tg_chat_id="-100500", agent_model="coder"))
    assert not g.blocked and g.reason == "admin"


def test_max_private_chat_key():
    db = _db({(9, "max_42"): True}, chat_row={"chat_type": "private", "added_by_user_id": 9})
    g = run(gate.check_llm_key(db, user_id=42, is_max=True, tg_chat_id="42", agent_model="coder"))
    assert not g.blocked and db.calls == [(9, "cloudru", "max_42")]


def test_trigger_web_author_key():
    db = _db({(5, "default"): True})
    owner = {"user_id": 5, "source": "web", "trigger_id": 1}
    g = run(gate.check_llm_key(db, user_id=0, is_telegram=True, initiated=True, trigger_owner=owner,
                               tg_chat_id="123", agent_model="coder"))
    assert not g.blocked and db.calls == [(5, "cloudru", "default")]


def test_trigger_without_key_blocked_admin_trigger_passes():
    owner = {"user_id": 5, "source": "web", "trigger_id": 1}
    g = run(gate.check_llm_key(_db(), user_id=0, is_max=True, initiated=True, trigger_owner=owner,
                               tg_chat_id="42", agent_model="coder"))
    assert g.blocked and g.message == gate.NO_LLM_KEY_MSG_MESSENGER
    owner = {"user_id": 56, "source": "web", "trigger_id": 2}
    g = run(gate.check_llm_key(_db(), user_id=0, is_max=True, initiated=True, trigger_owner=owner,
                               tg_chat_id="42", agent_model="coder"))
    assert not g.blocked and g.reason == "admin"


def test_key_read_error_blocks_non_admin():
    db = _db()
    db.pool.fetchrow = AsyncMock(side_effect=RuntimeError("db down"))
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked


# ── Исключение для новичков: флаг онбординга ──────────────────────────────

def _db_onb(demo_seen, secrets=None, chat_row=None):
    """Как _db, плюс pool.fetchval для user_onboarding."""
    db = _db(secrets, chat_row)
    db.pool.fetchval = AsyncMock(return_value=demo_seen)
    return db


def test_new_user_web_gets_shared_key():
    """Строки в user_onboarding нет (demo_seen = NULL) → первый ход на общем ключе."""
    db = _db_onb(None)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert not g.blocked and g.reason == "onboarding" and g.is_new_user and g.key is None


def test_new_user_with_demo_seen_false_gets_shared_key():
    db = _db_onb(False)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.reason == "onboarding" and not g.blocked


def test_onboarded_user_without_key_blocked():
    db = _db_onb(True)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked and g.reason == "web" and not g.is_new_user


def test_new_user_exception_switch_off(monkeypatch):
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_KEY", "0")
    db = _db_onb(None)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked and g.reason == "web"


def test_new_user_exception_does_not_touch_messenger():
    db = _db_onb(None, chat_row={"chat_type": "private", "added_by_user_id": None})
    g = run(gate.check_llm_key(db, user_id=42, is_max=True, tg_chat_id="42", agent_model="coder"))
    assert g.blocked and g.reason == "messenger"


def test_new_user_flag_read_error_is_not_newbie():
    db = _db()
    db.pool.fetchval = AsyncMock(side_effect=RuntimeError("db down"))
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked and g.reason == "web"
