"""Личный ключ cloud.ru: выбор ключа, подмена моделей на запрос, ошибка ключа."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet

from agent.core import agent_provider as ap
from agent.core import user_secrets as us

KEY = "Y2xvdWQ" + "Qw" * 20


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("USER_SECRETS_KEYS", Fernet.generate_key().decode())
    monkeypatch.setattr(us, "_fernet", None)
    ap._USER_LLM_CACHE.clear()


def _enc(uid, name="default", secret=KEY):
    payload = json.dumps({"v": 1, "u": uid, "p": "cloudru", "n": name, "s": secret})
    return us._f().encrypt(payload.encode()).decode()


def _pool(row):
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value=row)
    pool.execute = AsyncMock()
    return pool


def test_resolve_user_key():
    pool = _pool({"secret_enc": _enc(7)})
    k = asyncio.run(us.resolve_cloud_llm_key(pool, {"user_id": 7}))
    assert k.value == KEY and k.provider == "cloudru"
    assert KEY not in repr(k) and KEY not in str(k)


def test_resolve_falls_back_to_shared():
    assert asyncio.run(us.resolve_cloud_llm_key(_pool(None), {"user_id": 7})) is None
    assert asyncio.run(us.resolve_cloud_llm_key(_pool(None), None)) is None
    # чужой шифротекст не читается: общий ключ
    assert asyncio.run(us.resolve_cloud_llm_key(_pool({"secret_enc": _enc(8)}), {"user_id": 7})) is None


def test_resolve_messenger_secret_name():
    pool = _pool({"secret_enc": _enc(7, name="tg_100")})
    k = asyncio.run(us.resolve_cloud_llm_key(pool, {"user_id": 7, "secret_name": "tg_100"}))
    assert k and k.value == KEY
    assert "tg_100" in [str(a) for a in pool.fetchrow.await_args.args]


def test_all_models_take_user_key_by_default():
    reg = ap._REGISTRY
    assert reg.models and all(s.user_key_provider == "cloudru" for s in reg.models.values())


def test_request_scoped_models(monkeypatch):
    built = []
    def fake_build(spec, api_key=None, reasoning_level=None):
        built.append((spec.tag if hasattr(spec, "tag") else spec.model, api_key))
        return SimpleNamespace(key=api_key)
    monkeypatch.setattr(ap, "build_llm_from_spec", fake_build)
    tag = next(iter(ap._REGISTRY.models))
    shared = SimpleNamespace(key=None)
    cur = {"k": None}
    m = ap.RequestScopedModels({tag: shared}, lambda: cur["k"])
    assert m[tag] is shared
    cur["k"] = us.LLMKey(KEY)
    a = m[tag]; b = m[tag]
    assert a.key == KEY and a is b and len(built) == 1          # кэш по (tag, sha256)
    assert all(KEY not in str(k) for k in ap._USER_LLM_CACHE)   # значение ключа не в ключах кэша
    cur["k"] = us.LLMKey("Other" + "z" * 30)
    assert m[tag].key.startswith("Other") and len(built) == 2
    # провайдер не тот / модель вне реестра — общий инстанс
    cur["k"] = us.LLMKey(KEY, "routerai")
    assert m[tag] is shared
    m["x_test"] = shared; cur["k"] = us.LLMKey(KEY)
    assert m["x_test"] is shared
    # сломанный getter не валит запрос
    m2 = ap.RequestScopedModels({tag: shared}, lambda: 1 / 0)
    assert m2[tag] is shared and tag in m2 and len(m2) == 1


def test_model_opt_out(monkeypatch):
    tag = next(iter(ap._REGISTRY.models))
    spec = ap._REGISTRY.models[tag]
    monkeypatch.setitem(ap._REGISTRY.models, tag, ap.dataclasses.replace(spec, user_key_provider="")
                        if hasattr(ap, "dataclasses") else type(spec)(**{**spec.__dict__, "user_key_provider": ""}))
    assert ap.llm_for_user_key(tag, KEY) is None


@pytest.mark.parametrize("err,ok", [
    (Exception("Error code: 400 - {'code': 'InvalidArgument', 'message': 'invalid api key secret'}"), True),
    (Exception("Error code: 401 - Missing authorization in request"), True),
    (SimpleNamespace(status_code=403), True),
    (Exception("Error code: 429 - rate limit"), False),
    (Exception("Connection reset"), False),
    (None, False),
])
def test_is_llm_key_error(err, ok):
    assert us.is_llm_key_error(err) is ok


def _fake_build(monkeypatch, built):
    def fake_build(spec, api_key=None, reasoning_level=None):
        built.append((spec.tag, api_key))
        return SimpleNamespace(tag=spec.tag, key=api_key)
    monkeypatch.setattr(ap, "build_llm_from_spec", fake_build)


def test_lite_models_take_user_key_by_default():
    reg = ap._REGISTRY
    assert reg.lite_primary.user_key_provider == "cloudru"
    assert all(fb.user_key_provider == "cloudru" for fb in reg.lite_fallbacks if isinstance(fb, ap.ModelSpec))
    tags = ap.lite_chain_tags()
    assert tags[0] == reg.lite_primary.tag and len(tags) == 1 + len(reg.lite_fallbacks)


def test_lite_chain_for_key(monkeypatch):
    built = []
    _fake_build(monkeypatch, built)
    tags = ap.lite_chain_tags()
    shared = [SimpleNamespace(tag=t, key=None) for t in tags]
    # без ключа — общая цепочка как есть
    assert ap.lite_chain_for_key(shared, None) == shared
    user = ap.lite_chain_for_key(shared, us.LLMKey(KEY))
    assert [m.tag for m in user] == tags and all(m.key == KEY for m in user)
    # кэш по (tag, sha256): повтор не пересоздаёт инстансы
    n = len(built)
    ap.lite_chain_for_key(shared, us.LLMKey(KEY))
    assert len(built) == n
    # чужой провайдер ключа — общая цепочка; подменённая цепочка другой длины — не трогаем
    assert ap.lite_chain_for_key(shared, us.LLMKey(KEY, "routerai")) == shared
    assert ap.lite_chain_for_key(shared[:1], us.LLMKey(KEY)) == shared[:1]


def test_lite_opt_out(monkeypatch):
    built = []
    _fake_build(monkeypatch, built)
    prim = ap._REGISTRY.lite_primary
    monkeypatch.setattr(ap._REGISTRY, "lite_primary", type(prim)(**{**prim.__dict__, "user_key_provider": ""}))
    tags = ap.lite_chain_tags()
    shared = [SimpleNamespace(tag=t, key=None) for t in tags]
    user = ap.lite_chain_for_key(shared, us.LLMKey(KEY))
    assert user[0] is shared[0] and all(m.key == KEY for m in user[1:])


def test_llm_key_source():
    tag = next(iter(ap._REGISTRY.models))
    assert ap.llm_key_source(tag, us.LLMKey(KEY)) == "user"
    assert ap.llm_key_source(ap._REGISTRY.lite_primary.tag, us.LLMKey(KEY)) == "user"
    assert ap.llm_key_source(tag, None) == "shared"
    assert ap.llm_key_source(tag, us.LLMKey(KEY, "routerai")) == "shared"
    assert ap.llm_key_source("no_such_model", us.LLMKey(KEY)) == "shared"
    assert ap.llm_key_source(None, us.LLMKey(KEY)) == "shared"


def _lite_agent(chain, key):
    from agent.event_loop import HarnessAgent
    a = SimpleNamespace(_ctx_get=lambda k: key if k == "cloud_llm_key" else None)
    a._lite_chain = lambda: chain
    a._lite_ainvoke = HarnessAgent._lite_ainvoke.__get__(a)
    return a


def test_lite_key_error_stops_fallbacks():
    bad = SimpleNamespace(ainvoke=AsyncMock(side_effect=Exception("Error code: 400 - invalid api key secret")))
    fb = SimpleNamespace(ainvoke=AsyncMock(return_value="ok"))
    with pytest.raises(Exception, match="invalid api key"):
        asyncio.run(_lite_agent([bad, fb], us.LLMKey(KEY))._lite_ainvoke([]))
    fb.ainvoke.assert_not_awaited()
    # общий ключ или не ключевая ошибка — фолбэки как раньше
    assert asyncio.run(_lite_agent([bad, fb], None)._lite_ainvoke([])) == "ok"
    slow = SimpleNamespace(ainvoke=AsyncMock(side_effect=Exception("Error code: 429 - rate limit")))
    assert asyncio.run(_lite_agent([slow, fb], us.LLMKey(KEY))._lite_ainvoke([])) == "ok"


def test_agent_lite_chain_and_source(monkeypatch):
    from agent.event_loop import HarnessAgent
    built = []
    _fake_build(monkeypatch, built)
    tags = ap.lite_chain_tags()
    cur = {"k": None}
    a = SimpleNamespace(llm_lite=SimpleNamespace(tag=tags[0], key=None),
                        llm_lite_fallbacks=[SimpleNamespace(tag=t, key=None) for t in tags[1:]],
                        _ctx_get=lambda k: cur["k"] if k == "cloud_llm_key" else None)
    for name in ("_lite_chain", "lite_llm", "llm_key_source"):
        setattr(a, name, getattr(HarnessAgent, name).__get__(a))
    tag = next(iter(ap._REGISTRY.models))
    assert a.lite_llm() is a.llm_lite and a.llm_key_source(tag) == "shared"
    cur["k"] = us.LLMKey(KEY)
    assert a.lite_llm().key == KEY and all(m.key == KEY for m in a._lite_chain())
    assert a.llm_key_source(tag) == "user"
