import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import asyncio

import httpx
import pytest

from app.model_access import ModelAccess, fetch_access
from app.models_catalog import ModelsCatalog


def response(mode="keyless"):
    keyless = mode == "keyless"
    return {"mode": mode, "keyless": keyless,
            "model": "gigachat" if keyless else None,
            "locked": ["coder", "designer"] if keyless else [],
            "keyless_label": "GigaChat" if keyless else None}


@pytest.mark.parametrize("messenger", ["tg", "max"])
def test_access_is_per_chat_and_never_touches_catalog(messenger):
    calls = []

    def handler(req):
        calls.append(req)
        chat = req.url.params["chat_id"]
        return httpx.Response(200, json=response("user" if chat == "42" else "keyless"))

    catalog = ModelsCatalog("http://agent")
    before = catalog.snapshot()

    async def run():
        return await asyncio.gather(*[
            fetch_access("http://agent/", messenger, chat, transport=httpx.MockTransport(handler))
            for chat in [42, -100, 42, -101]
        ])

    accesses = asyncio.run(run())
    assert [a.allows("coder") for a in accesses] == [True, False, True, False]
    assert all(a.allows("gigachat") for a in accesses)
    assert all(r.url.path == "/internal/model-access" for r in calls)
    assert all(dict(r.url.params) == {"messenger": messenger, "chat_id": chat}
               for r, chat in zip(calls, ["42", "-100", "42", "-101"]))
    assert catalog.snapshot() == before
    assert catalog.default == "coder"


@pytest.mark.parametrize("mode", ["off", "admin", "user", "keyless"])
def test_backend_modes(mode):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=response(mode)))
    access = asyncio.run(fetch_access("http://agent", "tg", 42, transport=transport))
    assert access.mode == mode
    assert access.allows("gigachat")
    assert access.allows("coder") == (mode != "keyless")
    assert access.allows("new-model") == (mode != "keyless")


def test_access_is_refetched_after_key_changes_and_feature_toggle():
    modes = iter(["keyless", "user", "keyless", "off"])
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=response(next(modes))))

    async def run():
        return [await fetch_access("http://agent", "max", 42, transport=transport) for _ in range(4)]

    assert [a.allows("coder") for a in asyncio.run(run())] == [False, True, False, True]


@pytest.mark.parametrize("data", [
    {}, [], None, {"mode": "unknown"},
    {**response(), "keyless": False}, {**response(), "locked": "coder"},
    {**response(), "locked": [None]}, {**response(), "model": None},
    {**response(), "locked": ["gigachat"]}, {**response(), "keyless_label": []},
])
def test_invalid_access_fails_closed(data):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=data))
    access = asyncio.run(fetch_access("http://agent", "tg", 42, transport=transport))
    assert not access.allows("coder") and not access.allows("gigachat")
    assert "не изменена" in access.explanation()


@pytest.mark.parametrize("failure", ["http", "timeout", "json", "missing"])
def test_access_failure_does_not_infer_permissions_from_catalog_or_env(monkeypatch, failure):
    monkeypatch.delenv("KEYLESS_MODEL", raising=False)

    def handler(req):
        if failure == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if failure == "json":
            return httpx.Response(200, text="broken")
        return httpx.Response(404 if failure == "missing" else 503)

    access = asyncio.run(fetch_access("http://agent", "max", -100,
                                     transport=httpx.MockTransport(handler)))
    assert access.mode == "unavailable"
    assert not access.allows("gigachat") and not access.allows("coder")
    assert "Попробуйте позже" in access.explanation()


def test_explanation_fits_telegram_alert_and_explains_choices():
    access = ModelAccess("keyless", "gigachat", frozenset({"coder"}), "X" * 1000)
    text = access.explanation()
    assert len(text) <= 200
    assert "Переключите модель" in text and "добавьте ключ" in text
    assert "не изменена" in text
