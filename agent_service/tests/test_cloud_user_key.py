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
    def fake_build(spec, api_key=None):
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
