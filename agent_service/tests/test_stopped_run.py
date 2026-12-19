"""Остановка хода пользователем: частичный итог (tool_calls / tool_trace / токены) не теряется.

process_query отменяется посреди шага с тулами; HarnessAgent.pop_stopped_run отдаёт то,
что main.py кладёт в stop-сообщение (-> Kafka chat-messages -> chats).
"""
import asyncio

from langchain_core.tools import StructuredTool

from tests.conftest import ai
from tests.test_process_query import AnyArgs
from tests.test_process_query import h  # noqa: F401  (фикстура)


def _hanging_tool(name, started: asyncio.Event):
    async def _impl(**kwargs):
        started.set()
        await asyncio.Event().wait()  # висит, пока ход не отменят

    return StructuredTool.from_function(coroutine=_impl, name=name, description=f"slow {name}",
                                        args_schema=AnyArgs)


def _run_and_cancel(h, started_name="execute_shell_commands"):
    async def scenario():
        started = asyncio.Event()
        h.tools.append(_hanging_tool(started_name, started))
        task = asyncio.create_task(h.agent.process_query(
            user_input="собери", request_id="req-stop", user_id=56, chat_id="chat-1",
            database=h.db, agent_model="coder"))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return True
        return False

    return asyncio.run(scenario())


def test_stop_keeps_finished_and_inflight_tool_calls(h):
    h.add_tool("add", result="3")
    h.models["coder"].script = [
        ai(calls=[("add", {"x": 1})], usage=(100, 10)),
        ai(calls=[("execute_shell_commands", {"x": 2})], usage=(150, 20)),
    ]
    assert _run_and_cancel(h) is True

    part = h.agent.pop_stopped_run("req-stop")
    assert part is not None
    calls = part["tool_calls"]
    assert [(c["step"], c["name"], c["ok"]) for c in calls] == [
        (1, "add", True), (2, "execute_shell_commands", False)]
    assert calls[1]["stopped"] is True and "Остановлено" in calls[1]["err"]
    assert calls[1]["id"]
    assert part["agent_steps"] >= 2
    usage = part["tokens_usage"]
    assert usage["stopped"] is True
    assert usage["input_tokens"] == 250 and usage["output_tokens"] == 30
    assert usage["run_ms"] >= 0
    assert part["tool_trace"] and "execute_shell_commands" in part["tool_trace"]
    assert part["agent_model"]
    assert h.agent.pop_stopped_run("req-stop") is None  # забирается один раз


def test_stop_before_any_finished_tool_still_gives_usage(h):
    h.models["coder"].script = [ai(calls=[("execute_shell_commands", {})], usage=(40, 5))]
    assert _run_and_cancel(h) is True
    part = h.agent.pop_stopped_run("req-stop")
    assert [c["name"] for c in part["tool_calls"]] == ["execute_shell_commands"]
    assert part["tokens_usage"]["input_tokens"] == 40


def test_stopped_runs_bounded(h):
    agent = h.agent
    for i in range(agent.STOPPED_RUNS_MAX + 5):
        agent._stopped_runs[f"r{i}"] = agent._stopped_snapshot({"request_id": f"r{i}"}, {})
    assert len(agent._stopped_runs) <= agent.STOPPED_RUNS_MAX
    assert agent.pop_stopped_run(None) is None
