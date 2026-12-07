"""models_catalog: список моделей из agent_service, статусы, фолбэк на прошлый снимок."""
import asyncio

import httpx

from models_catalog import DEFAULT_MODELS, ModelItem, ModelsCatalog, button_text

CATALOG = {
    "default_model": "coder",
    "models": [
        {"id": "coder", "label": "GPT"},
        {"id": "designer", "label": "Claude"},
        {"id": "gigachat", "label": "GigaChat"},
        {"id": ""},              # мусор пропускаем
        "junk",
    ],
}
STATUS = {"providers": {"coder": {"up": True}, "gigachat": {"up": False, "reason": "timeout"}}}


def make(handler, **kw):
    calls = []

    def h(req):
        calls.append(req.url.path)
        return handler(req)

    return ModelsCatalog("http://agent:9001/", transport=httpx.MockTransport(h), **kw), calls


def ok_handler(req):
    if req.url.path == "/internal/models":
        return httpx.Response(200, json=CATALOG)
    if req.url.path == "/internal/providers_status":
        return httpx.Response(200, json=STATUS)
    return httpx.Response(404)


def test_defaults_before_first_load():
    cat, _ = make(ok_handler)
    assert [m.id for m in cat.snapshot()] == [m.id for m in DEFAULT_MODELS]
    assert cat.label(None) == "GPT"
    assert cat.label("unknown") == "unknown"


def test_refresh_loads_catalog_and_status():
    cat, calls = make(ok_handler)
    items = asyncio.run(cat.refresh())
    assert [(m.id, m.label, m.up) for m in items] == [
        ("coder", "GPT", True), ("designer", "Claude", None), ("gigachat", "GigaChat", False)]
    assert calls == ["/internal/models", "/internal/providers_status"]
    assert cat.label("gigachat") == "GigaChat"


def test_catalog_cached_status_not():
    cat, calls = make(ok_handler)
    asyncio.run(cat.refresh())
    asyncio.run(cat.refresh())
    assert calls.count("/internal/models") == 1
    assert calls.count("/internal/providers_status") == 2


def test_agent_down_keeps_defaults_and_known_ids():
    cat, _ = make(lambda req: httpx.Response(503))
    items = asyncio.run(cat.refresh())
    assert [m.id for m in items] == [m.id for m in DEFAULT_MODELS]
    assert all(m.up is None for m in items)
    assert asyncio.run(cat.is_known("coder"))
    assert not asyncio.run(cat.is_known("gigachat"))


def test_status_timeout_leaves_unknown():
    def h(req):
        if req.url.path == "/internal/providers_status":
            raise httpx.ReadTimeout("slow", request=req)
        return ok_handler(req)

    cat, _ = make(h)
    items = asyncio.run(cat.refresh())
    assert [m.up for m in items] == [None, None, None]


def test_default_model_falls_back_to_first_when_missing():
    cat, _ = make(lambda req: httpx.Response(200, json={"default_model": "nope", "models": [{"id": "x", "label": "X"}]}))
    asyncio.run(cat.refresh(with_status=False))
    assert cat.default == "x"


def test_button_text():
    assert button_text(ModelItem("coder", "GPT", True), "coder") == "\u2713 GPT"
    assert button_text(ModelItem("g", "GigaChat", False), "coder") == "GigaChat \u00b7 недоступна"
    assert button_text(ModelItem("d", "Claude"), "coder") == "Claude"
