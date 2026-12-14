"""Режим без личного ключа Cloud.ru (core/keyless.py, KEYLESS_MODEL)."""
import asyncio
import json

import pytest

from agent.core import keyless as kl
from agent.core import agent_provider as ap


TAG = "gigachat"


class _Pool:
    def __init__(self, has_key=False, fail=False):
        self.has_key, self.fail, self.calls = has_key, fail, []

    async def fetchval(self, sql, *args):
        self.calls.append(args)
        if self.fail:
            raise RuntimeError("db down")
        return 1 if self.has_key else None


class _DB:
    def __init__(self, pool):
        self.pool = pool


def run(c):
    return asyncio.get_event_loop().run_until_complete(c) if False else asyncio.run(c)


@pytest.fixture
def on(monkeypatch, tmp_path):
    monkeypatch.setenv("KEYLESS_MODEL", "GigaChat")
    monkeypatch.setenv("KEYLESS_TEXTS_FILE", str(tmp_path / "none.json"))
    kl._cache.update(path=None, mtime=None, data={})
    return tmp_path


def test_flag_off_and_unknown(monkeypatch):
    for v in ("", "0", "off", "none"):
        monkeypatch.setenv("KEYLESS_MODEL", v)
        assert kl.keyless_tag() is None
    monkeypatch.setenv("KEYLESS_MODEL", "no-such-model")
    assert kl.keyless_tag() is None  # опечатка не закрывает всем доступ
    assert run(kl.access_for_owner(_Pool(), {"user_id": 5})).mode == "off"


def test_alias_resolves(on):
    assert TAG in ap._REGISTRY.models
    assert kl.keyless_tag() == TAG


def test_access_modes(on):
    a = run(kl.access_for_owner(_Pool(False), {"user_id": 5}))
    assert a.mode == "keyless" and a.model == TAG
    assert TAG not in a.locked and set(a.locked) == set(ap._REGISTRY.models) - {TAG}
    d = a.to_dict()
    assert d["keyless"] is True and d["keyless_label"] == d["label"]
    assert run(kl.access_for_owner(_Pool(True), {"user_id": 5})).mode == "user"
    assert run(kl.access_for_owner(_Pool(False), {"user_id": 5, "is_admin": True})).mode == "admin"
    # служебный тик самоцикла
    assert run(kl.access_for_owner(_Pool(False), {"user_id": -100})).mode == "admin"
    # ошибка БД -> ключа нет -> fail closed на бесключевую модель
    assert run(kl.access_for_owner(_Pool(fail=True), {"user_id": 5})).mode == "keyless"
    # группа: владельца нет
    assert run(kl.access_for_owner(_Pool(True), {"user_id": None})).mode == "keyless"


def test_chat_secret_name_used(on):
    pool = _Pool(True)
    run(kl.access_for_owner(pool, {"user_id": 7, "secret_name": "tg_123"}))
    assert pool.calls[-1] == (7, "cloudru", "tg_123")


def test_request_keyless_model(on):
    assert kl.request_keyless_model({"user_id": 5}, False) == TAG
    assert kl.request_keyless_model({"user_id": 5}, True) is None
    assert kl.request_keyless_model({"user_id": 5, "is_admin": True}, False) is None
    assert kl.request_keyless_model({"user_id": -100}, False) is None


def test_gate_web(on):
    db = _DB(_Pool(False))
    g = run(kl.check_model_access(db, user_id=5, agent_model="coder", models=ap._REGISTRY.models))
    assert g.blocked and "GigaChat" in g.message
    g = run(kl.check_model_access(db, user_id=5, agent_model="gigachat", models=ap._REGISTRY.models))
    assert not g.blocked
    g = run(kl.check_model_access(_DB(_Pool(True)), user_id=5, agent_model="coder",
                                  models=ap._REGISTRY.models))
    assert not g.blocked and g.access.mode == "user"


def test_gate_messenger_text(on):
    g = run(kl.check_model_access(_DB(None), user_id=111, agent_model="coder",
                                  models=ap._REGISTRY.models, is_telegram=True, tg_chat_id="-100"))
    assert g.blocked and "/start" in g.message


def test_texts_file(on):
    f = on / "t.json"
    f.write_text(json.dumps({"web": "Только {model}. {x}", "system_prompt": "SP {model}"}), "utf-8")
    import os
    os.environ["KEYLESS_TEXTS_FILE"] = str(f)
    assert kl.blocked_message(is_messenger=False) == "Только GigaChat. {x}"
    assert kl.system_prompt_block() == "SP GigaChat"
    assert "GigaChat" in kl.blocked_message(is_messenger=True)  # нет поля -> fallback


def test_request_scoped_redirect():
    base = {"coder": "C", "gigachat": "G"}
    cur = {"t": None}
    m = ap.RequestScopedModels(base, lambda: None, lambda: cur["t"])
    assert m["coder"] == "C"
    cur["t"] = "gigachat"
    assert m["coder"] == "G" and m["gigachat"] == "G"
    cur["t"] = "missing"
    assert m["coder"] == "C"
    with pytest.raises(KeyError):
        m["nope"]
