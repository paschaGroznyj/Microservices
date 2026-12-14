import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

PREFIX = "max"


def payload(mode):
    keyless = mode == "keyless"
    return {"mode": mode, "keyless": keyless,
            "model": "gigachat" if keyless else None,
            "label": "GigaChat" if keyless else None,
            "keyless_label": "GigaChat" if keyless else None,
            "locked": ["coder", "designer"] if keyless else []}


@pytest.fixture
def env(monkeypatch):
    from app import bot

    state = SimpleNamespace(mode="keyless", failure=None, calls=[], settings={},
                            rendered=[], answers=[])
    client_type = httpx.AsyncClient

    def handler(req):
        assert req.url.path == "/internal/model-access"
        assert set(req.url.params) == {"messenger", "chat_id"}
        assert req.url.params["messenger"] == PREFIX
        state.calls.append(dict(req.url.params))
        if state.failure == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if state.failure == "connection":
            raise httpx.ConnectError("offline", request=req)
        if state.failure == "http":
            return httpx.Response(503)
        if state.failure == "json":
            return httpx.Response(200, text="broken")
        if state.failure == "schema":
            return httpx.Response(200, json={})
        mode = state.mode
        if isinstance(mode, dict):
            mode = mode[req.url.params["chat_id"]]
        return httpx.Response(200, json=payload(mode))

    monkeypatch.setattr(bot.model_access.httpx, "AsyncClient",
                        lambda **kw: client_type(**{**kw, "transport": httpx.MockTransport(handler)}))
    catalog = SimpleNamespace(
        default="coder", refresh=AsyncMock(),
        is_known=AsyncMock(side_effect=lambda tag: tag in {"coder", "designer", "gigachat"}),
        snapshot=lambda: [SimpleNamespace(id=tag, label=label, up=True) for tag, label in
                          [("coder", "GPT"), ("designer", "Claude"), ("gigachat", "GigaChat")]],
        label=lambda tag: tag or "GPT",
    )
    monkeypatch.setattr(bot, "MODELS", catalog)
    if PREFIX == "max":
        from app import menu
        monkeypatch.setattr(menu, "MODELS", catalog)
    allowed = AsyncMock(return_value=True)
    monkeypatch.setattr(bot, "is_allowed", allowed)

    async def get_settings(chat_id):
        return dict(state.settings.setdefault(str(chat_id), {"agent_model": "designer"}))

    async def save_settings(chat_id, patch):
        state.settings.setdefault(str(chat_id), {"agent_model": "designer"}).update(patch)
        return True

    save = AsyncMock(side_effect=save_settings)
    monkeypatch.setattr(bot, "get_chat_settings", get_settings)
    monkeypatch.setattr(bot, "save_chat_settings", save)

    async def tg_render(query, text, **kw):
        state.rendered.append({b.callback_data: b.to_dict() for row in
                               kw["reply_markup"].inline_keyboard for b in row})

    async def max_render(*args, **kw):
        state.rendered.append({b["payload"]: b for row in
                               kw["attachments"][0]["payload"]["buttons"] for b in row})

    async def answer(*args, **kw):
        state.answers.append((args, kw))

    if PREFIX == "tg":
        monkeypatch.setattr(bot.menu_ui, "edit_menu", tg_render)
    else:
        monkeypatch.setattr(bot, "client", SimpleNamespace(
            edit_message=AsyncMock(side_effect=max_render),
            send_message=AsyncMock(side_effect=max_render),
            answer_callback=AsyncMock(side_effect=answer)))

    async def invoke(action, chat_id=-100, actor=999):
        if PREFIX == "tg":
            query = SimpleNamespace(
                data=f"tg:{action}", from_user=SimpleNamespace(id=actor),
                message=SimpleNamespace(chat=SimpleNamespace(id=chat_id, type="group")),
                answer=AsyncMock(side_effect=answer))
            await bot.on_callback(SimpleNamespace(callback_query=query), None)
        else:
            await bot.handle_callback({
                "callback": {"callback_id": "cb", "payload": f"max:{action}",
                             "user": {"user_id": actor}},
                "message": {"recipient": {"chat_id": chat_id, "chat_type": "chat"},
                            "body": {"mid": "mid"}},
            })

    state.invoke = lambda *a, **kw: asyncio.run(invoke(*a, **kw))
    state.save = save
    state.allowed = allowed
    return state


def model_button(env, tag):
    return env.rendered[-1][f"{PREFIX}:set:model:{tag}"]


def assert_locks(env, locked):
    for tag in ["coder", "designer", "gigachat"]:
        button = model_button(env, tag)
        assert ("🔒" in button["text"]) == (tag in locked)
        if tag in locked:
            assert button.get("style") != "primary"
    assert f"{PREFIX}:menu:root" in env.rendered[-1]


def test_model_menu_refreshes_access_on_every_open(env):
    for mode in ["keyless", "user", "keyless", "admin", "off", "keyless"]:
        env.mode = mode
        env.invoke("menu:model")
        assert_locks(env, {"coder", "designer"} if mode == "keyless" else set())
    assert len(env.calls) == 6
    env.save.assert_not_awaited()
    assert env.settings["-100"]["agent_model"] == "designer"


@pytest.mark.parametrize("mode,tag,allowed", [
    ("keyless", "coder", False), ("keyless", "designer", False),
    ("keyless", "gigachat", True), ("off", "coder", True),
    ("user", "coder", True), ("admin", "coder", True),
])
def test_selection_uses_backend_access_and_preserves_locked_setting(env, mode, tag, allowed):
    env.mode = mode
    env.invoke(f"set:model:{tag}")
    assert len(env.calls) == 1
    if allowed:
        env.save.assert_awaited_once_with(-100 if PREFIX == "max" else "-100",
                                          {"agent_model": tag})
        assert env.settings["-100"]["agent_model"] == tag
        assert "✓" in model_button(env, tag)["text"]
    else:
        env.save.assert_not_awaited()
        assert env.settings["-100"]["agent_model"] == "designer"
        assert "✓" in model_button(env, "designer")["text"]
        assert "не изменена" in str(env.answers[-1])
        if PREFIX == "tg":
            assert env.answers[-1][1]["show_alert"] is True
    assert_locks(env, {"coder", "designer"} if mode == "keyless" else set())


def test_stale_unlocked_button_is_denied_after_key_removal(env):
    env.mode = "user"
    env.invoke("menu:model")
    assert_locks(env, set())
    env.mode = "keyless"
    env.invoke("set:model:coder")
    env.save.assert_not_awaited()
    assert env.settings["-100"]["agent_model"] == "designer"
    assert_locks(env, {"coder", "designer"})
    assert len(env.calls) == 2


def test_stale_locked_button_works_after_key_added_or_feature_disabled(env):
    for mode in ["user", "off"]:
        env.mode = "keyless"
        env.invoke("menu:model")
        env.mode = mode
        env.invoke("set:model:coder")
    assert env.save.await_count == 2
    assert len(env.calls) == 4
    assert_locks(env, set())


@pytest.mark.parametrize("failure", ["timeout", "connection", "http", "json", "schema"])
@pytest.mark.parametrize("tag", ["coder", "gigachat"])
def test_menu_and_callback_fail_closed_without_saving(env, failure, tag):
    env.mode = "user"
    env.invoke("menu:model")
    env.failure = failure
    env.invoke(f"set:model:{tag}")
    env.save.assert_not_awaited()
    assert env.settings["-100"]["agent_model"] == "designer"
    assert "не изменена" in str(env.answers[-1])
    assert_locks(env, {"coder", "designer", "gigachat"})
    env.invoke("menu:model")
    assert_locks(env, {"coder", "designer", "gigachat"})
    assert len(env.calls) == 3


def test_access_is_scoped_to_chat_not_callback_actor(env):
    env.mode = {"42": "user", "-100": "keyless"}
    for chat_id in [42, -100, 42, -100]:
        env.invoke("set:model:coder", chat_id=chat_id, actor=777)
        assert_locks(env, set() if chat_id == 42 else {"coder", "designer"})
    assert env.settings["42"]["agent_model"] == "coder"
    assert env.settings["-100"]["agent_model"] == "designer"
    assert env.save.await_count == 2
    assert [c["chat_id"] for c in env.calls] == ["42", "-100", "42", "-100"]


def test_unknown_model_still_refreshes_access_and_never_saves(env):
    env.invoke("set:model:forged")
    assert len(env.calls) == 1
    env.save.assert_not_awaited()
    assert "Неизвестная модель" in str(env.answers[-1])


def test_unregistered_chat_cannot_select_model(env):
    env.allowed.return_value = False
    env.invoke("set:model:gigachat")
    env.save.assert_not_awaited()
    assert not env.calls
