"""submit_task: ten-hour limit reaches sandbox without one-hour clamping."""
import asyncio
import contextvars
from types import SimpleNamespace
import httpx
import pytest
from agent.tools.sandbox import tool_submit_task as mod


@pytest.mark.parametrize("requested,expected", [(3601, 3601), (36000, 36000), (40000, 36000), (None, 120)])
def test_timeout_sent_to_sandbox(monkeypatch, requested, expected):
    bodies = []
    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json):
            bodies.append(json)
            return httpx.Response(200, json={"status": "pending"}, request=httpx.Request("POST", url))
    monkeypatch.setattr(mod.httpx, "AsyncClient", Client)
    ctx = contextvars.ContextVar("ctx", default={"chat_id": "c", "user_id": 56})
    agent = SimpleNamespace(_request_ctx=ctx)
    tool = {t.name: t for t in mod.make_submit_tools(agent)}["submit_task"]
    args = {"code": "print(1)", "workspace_id": "w", "label": "long"}
    if requested is not None:
        args["timeout"] = requested
    result = asyncio.run(tool.ainvoke(args))
    assert result["ok"], result
    assert bodies[0]["timeout"] == expected
    assert "1-36000" in tool.description and "10 hours" in tool.description
