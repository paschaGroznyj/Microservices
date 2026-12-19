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
    monkeypatch.delenv("ONBOARDING_SHARED_LLM_KEY", raising=False)
    monkeypatch.delenv("ONBOARDING_SHARED_LLM_REQUESTS", raising=False)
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
    pool.fetchval = AsyncMock(return_value=None)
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


def test_tg_group_uses_key_of_owner_who_added_group():
    # Вся группа сидит на ключе добавившего эту группу (user_id=5, ключ tg_-100500)
    db = _db({(5, "tg_-100500"): True}, chat_row={"chat_type": "group", "added_by_user_id": 5})
    # Рядовой участник группы пишет в группу:
    g = run(gate.check_llm_key(db, user_id=99999, is_telegram=True, tg_chat_id="-100500", agent_model="coder"))
    assert not g.blocked and g.reason == "user"
    assert db.calls == [(5, "cloudru", "tg_-100500")]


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


@pytest.mark.parametrize("src,author", [("max", 7077102), ("tg", 111), ("web", 77)])
def test_trigger_in_chat_uses_chat_key_any_author(src, author):
    # Ключ привязан к MAX-чату владельцем 29137: любой триггер в чате работает на нём
    db = _db({(29137, "max_-77"): True}, chat_row={"chat_type": "group", "added_by_user_id": 29137})
    owner = {"user_id": author, "source": src, "trigger_id": 51}
    g = run(gate.check_llm_key(db, user_id=0, is_max=True, initiated=True, trigger_owner=owner,
                               tg_chat_id="-77", agent_model="coder"))
    assert not g.blocked and g.reason == "user"
    assert db.calls == [(29137, "cloudru", "max_-77")]


def test_trigger_in_chat_without_chat_key_falls_back_to_web_author():
    db = _db({(5, "default"): True}, chat_row={"chat_type": "private", "added_by_user_id": 9})
    owner = {"user_id": 5, "source": "web", "trigger_id": 3}
    g = run(gate.check_llm_key(db, user_id=0, is_telegram=True, initiated=True, trigger_owner=owner,
                               tg_chat_id="123", agent_model="coder"))
    assert not g.blocked and db.calls == [(9, "cloudru", "tg_123"), (5, "cloudru", "default")]


def test_trigger_in_chat_messenger_author_no_chat_key_blocked():
    db = _db({(7077102, "default"): True}, chat_row={"chat_type": "group", "added_by_user_id": 29137})
    owner = {"user_id": 7077102, "source": "max", "trigger_id": 51}
    g = run(gate.check_llm_key(db, user_id=0, is_max=True, initiated=True, trigger_owner=owner,
                               tg_chat_id="-77", agent_model="coder"))
    assert g.blocked and db.calls == [(29137, "cloudru", "max_-77")]


def test_media_key_owner_trigger_in_chat():
    o = el.media_key_owner(0, is_telegram=False, is_max=True, initiated=True,
                           trigger_owner={"user_id": 7077102, "source": "max"},
                           messenger_owner_id=29137, messenger_chat_id="-77")
    assert o == {"user_id": 29137, "is_admin": False, "secret_name": "max_-77"}
    o = el.media_key_owner(0, is_telegram=True, is_max=False, initiated=True,
                           trigger_owner={"user_id": 5, "source": "web"},
                           messenger_owner_id=None, messenger_chat_id="1")
    assert o == {"user_id": 5, "is_admin": False}


def test_key_read_error_blocks_non_admin():
    db = _db()
    db.pool.fetchrow = AsyncMock(side_effect=RuntimeError("db down"))
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked


# Trial: eligibility and counter are persistent, independent of demo_seen.

def _db_trial(used):
    db = _db()
    db.pool.fetchval = AsyncMock(return_value=used)
    return db


@pytest.mark.parametrize("used", [1, 2, 3])
def test_trial_request_passes(used):
    db = _db_trial(used)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert not g.blocked and g.reason == "onboarding" and g.is_new_user and g.key is None
    db.pool.fetchval.assert_awaited_once_with(gate.CLAIM_ONBOARDING_REQUEST_SQL, 5, 3)


def test_exhausted_or_ineligible_user_blocked():
    g = run(gate.check_llm_key(_db_trial(None), user_id=5, agent_model="coder"))
    assert g.blocked and g.reason == "web" and not g.is_new_user


@pytest.mark.parametrize("value,expected", [("5", 5), ("0", 0), ("-1", 0), ("bad", 3)])
def test_trial_limit_configuration(monkeypatch, value, expected):
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_REQUESTS", value)
    assert gate.onboarding_request_limit() == expected
    db = _db_trial(1)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder"))
    assert g.blocked == (expected == 0)
    if expected:
        assert db.pool.fetchval.await_args.args[-1] == expected
    else:
        db.pool.fetchval.assert_not_awaited()


def test_trial_switch_off(monkeypatch):
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_KEY", "0")
    db = _db_trial(1)
    assert run(gate.check_llm_key(db, user_id=5, agent_model="coder")).blocked
    db.pool.fetchval.assert_not_awaited()


@pytest.mark.parametrize("kwargs", [
    {"is_max": True, "tg_chat_id": "42"},
    {"is_telegram": True, "tg_chat_id": "42"},
    {"initiated": True, "trigger_owner": {"user_id": 5, "source": "web"}},
])
def test_trial_not_used_by_messenger_or_trigger(kwargs):
    db = _db_trial(1)
    assert run(gate.check_llm_key(db, user_id=42, agent_model="coder", **kwargs)).blocked
    db.pool.fetchval.assert_not_awaited()


def test_trial_does_not_consume_for_personal_key_or_admin():
    for db, uid in [(_db({(5, "default"): True}), 5), (_db_trial(1), 56)]:
        assert not run(gate.check_llm_key(db, user_id=uid, agent_model="coder")).blocked
        db.pool.fetchval.assert_not_awaited()


def test_trial_db_error_blocks():
    db = _db()
    db.pool.fetchval = AsyncMock(side_effect=RuntimeError("db down"))
    assert run(gate.check_llm_key(db, user_id=5, agent_model="coder")).blocked


@pytest.mark.parametrize("uid", [None, "bad", 0, -1])
def test_invalid_user_no_trial(uid):
    db = _db_trial(1)
    assert not run(gate.claim_onboarding_request(db.pool, uid))
    db.pool.fetchval.assert_not_awaited()


def test_background_request_cannot_spend_trial():
    db = _db_trial(1)
    g = run(gate.check_llm_key(db, user_id=5, agent_model="coder", allow_onboarding_trial=False))
    assert g.blocked
    db.pool.fetchval.assert_not_awaited()


@pytest.fixture(autouse=True)
def _no_local_copy(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_KEY_MESSAGES_FILE", str(tmp_path / "absent.json"))


def test_external_copy(monkeypatch, tmp_path):
    import json
    p = tmp_path / "messages.json"
    p.write_text(json.dumps({"web": "Web copy", "messenger": "Bot copy"}))
    monkeypatch.setenv("LLM_KEY_MESSAGES_FILE", str(p))
    assert gate.blocked_message(is_messenger=False, is_group=False) == "Web copy"
    assert gate.blocked_message(is_messenger=True, is_group=False) == "Bot copy"
    assert gate.blocked_message(is_messenger=True, is_group=True) == "Bot copy"
    p.write_text('{')
    assert gate.blocked_message(is_messenger=False, is_group=False) == gate.NO_LLM_KEY_MSG_WEB
    p.write_text(json.dumps({"web": [], "messenger": " "}))
    assert gate.blocked_message(is_messenger=True, is_group=True) == gate.NO_LLM_KEY_MSG_MESSENGER
