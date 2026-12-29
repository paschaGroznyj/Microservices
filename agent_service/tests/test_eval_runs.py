"""Eval-прогоны: цикл агента с фейковой LLM и фейковым tool-bridge, API и модель."""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage

from agent.core import agent_provider
from agent.eval import runner as runner_mod
from agent.eval.bridge_client import BridgeClient
from agent.eval.runner import EvalError, EvalRunManager, strict_model_tag
from agent.eval.tools import clip
from api import eval_api


class FakeLLM:
    model_name = "fake/model-1"

    def __init__(self):
        self.bound = None

    def bind_tools(self, tools, **kw):
        self.bound = [t.name for t in tools]
        return self


def _ai(content="", calls=None, inp=100, out=10):
    m = AIMessage(content=content, tool_calls=calls or [])
    m.usage_metadata = {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
                        "input_token_details": {"cache_read": 40}}
    return m


class FakeAgent:
    def __init__(self, models):
        import contextvars
        self.AGENT_MODELS = models
        self._request_ctx = contextvars.ContextVar("ctx", default=None)


def _bridge_transport(files, log):
    def handler(req: httpx.Request):
        assert req.headers["authorization"] == "Bearer tok-0123456789abcdef"
        body = json.loads(req.content)
        log.append((req.url.path, body))
        if req.url.path == "/exec":
            return httpx.Response(200, json={"return_code": 0, "stdout": f"ran {body['command']}", "stderr": ""})
        if req.url.path == "/read":
            if body["path"] not in files:
                return httpx.Response(404, json={"error": "no such file"})
            return httpx.Response(200, json={"content": files[body["path"]]})
        if req.url.path == "/write":
            files[body["path"]] = body["content"]
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"error": "?"})
    return httpx.MockTransport(handler)


def _run_script(script, monkeypatch, files=None, max_steps=10, timeout=5):
    files = {} if files is None else files
    log = []
    seen_messages = []

    async def stream(llm, messages, iteration=0, error_info=None):
        seen_messages.append(list(messages))
        item = script[iteration]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return await item()
        return item

    transport = _bridge_transport(files, log)
    orig = BridgeClient.__init__

    def patched(self, base_url, token, client=None):
        orig(self, base_url, token, client=httpx.AsyncClient(base_url=base_url, transport=transport))
    monkeypatch.setattr(BridgeClient, "__init__", patched)

    llm = FakeLLM()
    agent = FakeAgent({"coder": llm})
    monkeypatch.setattr(runner_mod, "strict_model_tag", lambda m, models: "coder")

    async def go():
        mgr = EvalRunManager(lambda: agent, stream_fn=stream)
        run = mgr.start(instruction="make hello.txt", model="coder", bridge_url="http://bridge:1",
                        bridge_token="tok-0123456789abcdef", max_steps=max_steps, timeout_sec=timeout)
        await run.task
        return run
    run = asyncio.run(go())
    return run, files, log, seen_messages, llm


def test_tool_loop_runs_in_bridge_and_records_trajectory(monkeypatch):
    script = [
        _ai("", [{"name": "write_file", "args": {"path": "/app/hello.txt", "content": "hi\n"}, "id": "c1"}]),
        _ai("", [{"name": "bash", "args": {"command": "cat /app/hello.txt"}, "id": "c2"},
                 {"name": "read_file", "args": {"path": "/app/hello.txt"}, "id": "c3"}]),
        _ai("Done: created /app/hello.txt"),
    ]
    run, files, log, seen, llm = _run_script(script, monkeypatch)
    assert run.status == "completed", run.error
    assert run.final_message == "Done: created /app/hello.txt"
    assert files["/app/hello.txt"] == "hi\n"
    assert [p for p, _ in log] == ["/write", "/exec", "/read"]
    assert log[1][1]["timeout_sec"] == 180
    assert llm.bound == ["bash", "read_file", "write_file", "edit_file"]
    # без истории, журнала и т.п.: system + задача
    assert len(seen[0]) == 2 and seen[0][1].content == "make hello.txt"
    # каждый tool_call получил ToolMessage с тем же id
    tm = [m for m in seen[2] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tm] == ["c1", "c2", "c3"]
    assert "ran cat /app/hello.txt" in tm[1].content and "1\thi" in tm[2].content
    assert run.llm_calls == 3 and run.tool_calls == 3
    assert run.usage["input_tokens"] == 300 and run.usage["output_tokens"] == 30
    assert run.usage["cache_read_tokens"] == 120
    t = run.trajectory()
    assert t["schema_version"].startswith("ATIF-") and t["agent"]["model_name"] == "fake/model-1"
    assert [s["source"] for s in t["steps"]] == ["user", "agent", "agent", "agent"]
    assert t["steps"][2]["observation"]["results"][0]["source_call_id"] == "c2"
    assert t["final_metrics"]["total_prompt_tokens"] == 300


def test_tool_errors_go_back_to_model(monkeypatch):
    script = [
        _ai("", [{"name": "read_file", "args": {"path": "/nope"}, "id": "a"},
                 {"name": "rm_rf", "args": {}, "id": "b"},
                 {"name": "edit_file", "args": {"path": "/f", "old_str": "x", "new_str": "y"}, "id": "c"}]),
        _ai("gave up"),
    ]
    run, files, log, seen, _ = _run_script(script, monkeypatch, files={"/f": "xx"})
    assert run.status == "completed"
    tm = {m.tool_call_id: m.content for m in seen[1] if isinstance(m, ToolMessage)}
    assert "no such file" in tm["a"]
    assert "unknown tool 'rm_rf'" in tm["b"]
    assert "occurs 2 times" in tm["c"] and files["/f"] == "xx"


def test_invalid_tool_call_gets_answer(monkeypatch):
    bad = AIMessage(content="", invalid_tool_calls=[{"name": "bash", "args": "{oops", "id": "z", "error": "json"}])
    run, _, _, seen, _ = _run_script([bad, _ai("ok")], monkeypatch)
    assert run.status == "completed"
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "z" for m in seen[1])


def test_max_steps_and_llm_failure(monkeypatch):
    loop = _ai("", [{"name": "bash", "args": {"command": "true"}, "id": "x"}])
    run, *_ = _run_script([loop, loop, loop], monkeypatch, max_steps=2)
    assert run.status == "max_steps" and run.llm_calls == 2

    async def none():
        return None
    run, *_ = _run_script([none], monkeypatch)
    assert run.status == "failed" and "no response" in run.error


def test_timeout_and_cancel(monkeypatch):
    async def slow():
        await asyncio.sleep(30)
    run, *_ = _run_script([slow], monkeypatch, timeout=0.2)
    assert run.status == "timeout"

    files, log = {}, []
    transport = _bridge_transport(files, log)
    orig = BridgeClient.__init__
    monkeypatch.setattr(BridgeClient, "__init__", lambda self, u, t, client=None: orig(
        self, u, t, client=httpx.AsyncClient(base_url=u, transport=transport)))
    monkeypatch.setattr(runner_mod, "strict_model_tag", lambda m, models: "coder")

    async def go():
        async def stream(*a, **k):
            await asyncio.sleep(30)
        mgr = EvalRunManager(lambda: FakeAgent({"coder": FakeLLM()}), stream_fn=stream)
        run = mgr.start(instruction="x", model=None, bridge_url="http://b:1",
                        bridge_token="tok-0123456789abcdef")
        await asyncio.sleep(0.05)
        assert run.status == "running"
        await mgr.cancel(run.run_id)
        return run
    run = asyncio.run(go())
    assert run.status == "cancelled" and run.finished_at


def test_parallel_runs_have_separate_reasoning_ctx(monkeypatch):
    agent = FakeAgent({"coder": FakeLLM()})
    seen = {}

    async def stream(llm, messages, iteration=0, error_info=None):
        await asyncio.sleep(0.01)
        seen[messages[1].content] = agent._request_ctx.get()["reasoning_level"]
        return _ai("done")
    monkeypatch.setattr(runner_mod, "strict_model_tag", lambda m, models: "coder")

    async def go():
        mgr = EvalRunManager(lambda: agent, stream_fn=stream)
        a = mgr.start(instruction="A", model=None, bridge_url="http://b:1",
                      bridge_token="tok-0123456789abcdef", reasoning_level="low")
        b = mgr.start(instruction="B", model=None, bridge_url="http://b:1",
                      bridge_token="tok-0123456789abcdef", reasoning_level="high")
        await asyncio.gather(a.task, b.task)
        assert agent._request_ctx.get() is None  # контекст вызывающего не тронут
    asyncio.run(go())
    assert seen == {"A": "low", "B": "high"}


def test_strict_model_tag_rejects_unknown():
    reg = agent_provider._REGISTRY
    tag = next(iter(reg.models))
    models = {t: object() for t in reg.models}
    assert strict_model_tag(tag, models) == tag
    assert strict_model_tag(None, models) == agent_provider.resolve_model_tag(None, models)
    spec_model = reg.models[tag].model
    if spec_model:
        assert strict_model_tag(spec_model, models) == tag
    for alias, t in reg.aliases.items():
        if t in models:
            assert strict_model_tag(alias, models) == t
            break
    with pytest.raises(EvalError):
        strict_model_tag("no-such-model-xyz", models)


def test_clip_keeps_head_and_tail():
    s = "A" * 50_000 + "TAIL"
    c = clip(s, 1000)
    assert len(c) < 1100 and c.endswith("TAIL") and "truncated" in c


def _client(monkeypatch, token="secret-token"):
    if token is None:
        monkeypatch.delenv("EVAL_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("EVAL_API_TOKEN", token)
    app = FastAPI()
    app.include_router(eval_api.eval_router)
    return TestClient(app)


def test_api_disabled_without_token(monkeypatch):
    eval_api.set_manager(EvalRunManager(lambda: None))
    c = _client(monkeypatch, token=None)
    assert c.get("/eval/runs/x", headers={"Authorization": "Bearer "}).status_code == 404


def test_api_auth_and_lifecycle(monkeypatch):
    calls = {}

    class Mgr:
        def start(self, **kw):
            calls.update(kw)
            from types import SimpleNamespace
            return SimpleNamespace(run_id="r1", status="queued", model_tag="coder")

        def get(self, rid):
            from types import SimpleNamespace
            return SimpleNamespace(snapshot=lambda with_trajectory=False: {
                "run_id": rid, "status": "completed", "trajectory": with_trajectory}) if rid == "r1" else None

        async def cancel(self, rid):
            return self.get(rid)
    eval_api.set_manager(Mgr())
    c = _client(monkeypatch)
    body = {"instruction": "do", "model": "coder", "bridge_url": "http://172.18.0.1:5000",
            "bridge_token": "b" * 32}
    assert c.post("/eval/runs", json=body).status_code == 401
    assert c.post("/eval/runs", json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
    h = {"Authorization": "Bearer secret-token"}
    r = c.post("/eval/runs", json=body, headers=h)
    assert r.status_code == 200 and r.json() == {"run_id": "r1", "status": "queued", "model": "coder"}
    assert calls["bridge_token"] == "b" * 32 and calls["max_steps"] == 100
    assert c.post("/eval/runs", json={**body, "bridge_url": "file:///etc"}, headers=h).status_code == 400
    assert c.post("/eval/runs", json={**body, "bridge_token": "short"}, headers=h).status_code == 422
    assert c.get("/eval/runs/r1?trajectory=1", headers=h).json()["trajectory"] is True
    assert c.get("/eval/runs/zz", headers=h).status_code == 404
    assert c.post("/eval/runs/r1/cancel", headers=h).status_code == 200


def test_api_unknown_model_is_400(monkeypatch):
    agent = FakeAgent({t: FakeLLM() for t in agent_provider._REGISTRY.models})
    eval_api.set_manager(EvalRunManager(lambda: agent))
    c = _client(monkeypatch)
    r = c.post("/eval/runs", headers={"Authorization": "Bearer secret-token"},
               json={"instruction": "x", "model": "gpt-nonexistent", "bridge_url": "http://h:1",
                     "bridge_token": "b" * 32})
    assert r.status_code == 400 and "unknown model" in r.json()["detail"]
