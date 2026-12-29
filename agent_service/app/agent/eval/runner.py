"""Eval-прогоны агента для внешних бенчмарков (Harbor и т. п.).

Прогон — изолированная сессия: без истории чата, бортового журнала, памяти,
БД-инструментов и отправки в gateway. Модель берётся из общего реестра
HarnessAgent.AGENT_MODELS (те же провайдеры, ключи и reasoning_level, что в чате),
вызов модели идёт через тот же _astream_collect (ретраи, reasoning, учёт usage).
Файловые и shell-инструменты исполняются в среде задачи через tool-bridge
адаптера: агент не видит ни хост, ни наши воркспейсы.

Состояние прогонов живёт в памяти процесса agent_service (один воркер).
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from ..core.agent_provider import get_real_model_name, resolve_model_tag
from ..core.token_usage import add_usage, normalize_usage
from .bridge_client import BridgeClient
from .prompt import EVAL_SYSTEM_PROMPT
from .tools import build_eval_tools, clip

logger = logging.getLogger(__name__)

TERMINAL = {"completed", "failed", "cancelled", "timeout", "max_steps"}
MAX_PARALLEL_RUNS = 16
RUN_RETENTION_SEC = 3600


class EvalError(ValueError):
    """Ошибка запроса (400): неизвестная модель, лимит прогонов и т. п."""


def strict_model_tag(requested: str | None, models) -> str:
    """resolve_model_tag молча откатывается на модель по умолчанию.

    Для бенчмарка это недопустимо: результат записался бы не той модели.
    Пустое имя — модель по умолчанию, неизвестное — ошибка.
    """
    tag = resolve_model_tag(requested, models)
    if not requested or not str(requested).strip():
        return tag
    req = str(requested).strip()
    known = {tag}
    try:
        known.add(get_real_model_name(models[tag]))
    except Exception:  # noqa: BLE001
        pass
    from ..core.agent_provider import _REGISTRY  # noqa: PLC0415
    known |= {a for a, t in _REGISTRY.aliases.items() if t == tag}
    spec = _REGISTRY.models.get(tag)
    if spec is not None and getattr(spec, "model", None):
        known.add(spec.model)
    if req not in known:
        raise EvalError(f"unknown model: {req!r}")
    return tag


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for p in content or []:
        if isinstance(p, dict) and p.get("type") == "text":
            parts.append(p.get("text") or "")
        elif isinstance(p, str):
            parts.append(p)
    return "".join(parts)


@dataclass
class EvalRun:
    run_id: str
    instruction: str
    model_tag: str
    bridge: BridgeClient
    max_steps: int
    timeout_sec: float
    reasoning_level: str | None = None
    status: str = "queued"
    final_message: str | None = None
    error: str | None = None
    model_name: str | None = None
    usage: dict = field(default_factory=lambda: {
        "input_tokens": 0, "output_tokens": 0,
        "cache_read_tokens": 0, "cache_creation_tokens": 0})
    llm_calls: int = 0
    tool_calls: int = 0
    steps: list[dict] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    task: asyncio.Task | None = None

    def snapshot(self, with_trajectory: bool = False) -> dict:
        out = {
            "run_id": self.run_id, "status": self.status,
            "model": self.model_tag, "model_name": self.model_name,
            "final_message": self.final_message, "error": self.error,
            "usage": dict(self.usage), "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls, "n_steps": len(self.steps),
            "started_at": self.started_at, "finished_at": self.finished_at,
            "duration_sec": round((self.finished_at or time.time()) - self.started_at, 3),
        }
        if with_trajectory:
            out["trajectory"] = self.trajectory()
        return out

    def trajectory(self) -> dict:
        """Траектория в формате ATIF (Harbor пишет её в trajectory.json)."""
        u = self.usage
        return {
            "schema_version": "ATIF-v1.6",
            "session_id": self.run_id,
            "agent": {"name": "augent", "version": "eval-1", "model_name": self.model_name},
            "steps": self.steps,
            "final_metrics": {
                "total_prompt_tokens": u["input_tokens"],
                "total_completion_tokens": u["output_tokens"],
                "total_cached_tokens": u["cache_read_tokens"],
                "total_steps": len(self.steps),
                "extra": {"llm_calls": self.llm_calls, "tool_calls": self.tool_calls,
                          "status": self.status, "error": self.error},
            },
        }


class EvalRunManager:
    def __init__(self, agent_getter: Callable[[], Any], stream_fn: Callable | None = None):
        # agent_getter: lambda: глобальный HarnessAgent из main.py (создаётся в lifespan)
        self._agent_getter = agent_getter
        self._stream_fn = stream_fn
        self.runs: dict[str, EvalRun] = {}

    def _gc(self) -> None:
        now = time.time()
        for rid in [r.run_id for r in self.runs.values()
                    if r.finished_at and now - r.finished_at > RUN_RETENTION_SEC]:
            self.runs.pop(rid, None)

    def start(self, *, instruction: str, model: str | None, bridge_url: str,
              bridge_token: str, max_steps: int = 100, timeout_sec: float = 3600,
              reasoning_level: str | None = None) -> EvalRun:
        self._gc()
        agent = self._agent_getter()
        if agent is None:
            raise EvalError("agent is not ready")
        if sum(1 for r in self.runs.values() if r.status not in TERMINAL) >= MAX_PARALLEL_RUNS:
            raise EvalError(f"too many active eval runs (max {MAX_PARALLEL_RUNS})")
        tag = strict_model_tag(model, agent.AGENT_MODELS)
        run = EvalRun(
            run_id=uuid.uuid4().hex, instruction=instruction, model_tag=tag,
            bridge=BridgeClient(bridge_url, bridge_token),
            max_steps=max_steps, timeout_sec=timeout_sec, reasoning_level=reasoning_level,
        )
        self.runs[run.run_id] = run
        run.task = asyncio.create_task(self._run(agent, run), name=f"eval-{run.run_id}")
        return run

    def get(self, run_id: str) -> EvalRun | None:
        return self.runs.get(run_id)

    async def cancel(self, run_id: str) -> EvalRun | None:
        run = self.runs.get(run_id)
        if run is None:
            return None
        if run.task and not run.task.done():
            run.task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(run.task), 10)
            except BaseException:  # noqa: BLE001  CancelledError/таймаут: статус уже выставлен
                pass
        return run

    async def _run(self, agent, run: EvalRun) -> None:
        run.status = "running"
        # request-local контекст HarnessAgent: RequestScopedModels читает из него
        # reasoning_level. Таск получил копию контекста, чужие ходы не задеты.
        agent._request_ctx.set({
            "request_id": f"eval-{run.run_id}",
            "chat_id": f"eval:{run.run_id}",
            "gateway_target": "eval",
            "reasoning_level": run.reasoning_level,
        })
        try:
            await asyncio.wait_for(self._loop(agent, run), run.timeout_sec)
        except asyncio.TimeoutError:
            run.status, run.error = "timeout", f"timeout after {run.timeout_sec}s"
        except asyncio.CancelledError:
            run.status = "cancelled"
            raise
        except Exception as e:  # noqa: BLE001
            logger.exception("[eval] run %s failed", run.run_id)
            run.status, run.error = "failed", f"{type(e).__name__}: {e}"
        finally:
            run.finished_at = time.time()
            await run.bridge.aclose()
            logger.info("[eval] run %s -> %s steps=%d llm=%d tools=%d usage=%s",
                        run.run_id, run.status, len(run.steps), run.llm_calls,
                        run.tool_calls, run.usage)

    async def _loop(self, agent, run: EvalRun) -> None:
        stream = self._stream_fn
        if stream is None:
            from ..event_loop import _astream_collect  # noqa: PLC0415  тяжёлый модуль
            stream = _astream_collect
        llm = agent.AGENT_MODELS[run.model_tag]
        run.model_name = get_real_model_name(llm)
        tools = build_eval_tools(run.bridge)
        by_name = {t.name: t for t in tools}
        llm_t = llm.bind_tools(tools)

        messages: list = [SystemMessage(content=EVAL_SYSTEM_PROMPT),
                          HumanMessage(content=run.instruction)]
        run.steps.append({"step_id": 1, "timestamp": _now(), "source": "user",
                          "message": run.instruction})

        for iteration in range(run.max_steps):
            err: dict = {}
            resp = await stream(llm_t, messages, iteration=iteration, error_info=err)
            if resp is None:
                raise RuntimeError(err.get("reason") or "LLM returned no response")
            run.llm_calls += 1
            usage = normalize_usage(resp)
            add_usage(run.usage, usage)
            messages.append(resp)

            calls = list(getattr(resp, "tool_calls", None) or [])
            invalid = list(getattr(resp, "invalid_tool_calls", None) or [])
            text = _text_of(resp.content)
            step = {
                "step_id": len(run.steps) + 1, "timestamp": _now(), "source": "agent",
                "model_name": run.model_name, "message": text,
                "metrics": {"prompt_tokens": usage["input_tokens"],
                            "completion_tokens": usage["output_tokens"],
                            "cached_tokens": usage["cache_read_tokens"]},
            }
            reasoning = (getattr(resp, "additional_kwargs", None) or {}).get("reasoning_content")
            if reasoning:
                step["reasoning_content"] = str(reasoning)
            if not calls and not invalid:
                run.steps.append(step)
                run.final_message = text
                run.status = "completed"
                return

            step["tool_calls"] = [{"tool_call_id": c["id"], "function_name": c["name"],
                                   "arguments": c.get("args") or {}} for c in calls]
            results = []
            for c in calls:
                run.tool_calls += 1
                tool = by_name.get(c["name"])
                if tool is None:
                    out = f"Error: unknown tool {c['name']!r}. Available: {', '.join(by_name)}"
                else:
                    try:
                        out = await tool.ainvoke(c.get("args") or {})
                    except Exception as e:  # noqa: BLE001  ошибку видит модель
                        out = f"Error: {type(e).__name__}: {e}"
                out = clip(str(out))
                messages.append(ToolMessage(content=out, tool_call_id=c["id"]))
                results.append({"source_call_id": c["id"], "content": out})
            for c in invalid:
                # битый JSON аргументов: отвечаем модели, иначе провайдер отклонит историю
                cid = c.get("id") or uuid.uuid4().hex
                out = f"Error: invalid JSON arguments for {c.get('name')}: {str(c.get('args'))[:500]}"
                messages.append(ToolMessage(content=out, tool_call_id=cid))
                results.append({"source_call_id": cid, "content": out})
            step["observation"] = {"results": results}
            run.steps.append(step)

        run.status = "max_steps"
        run.error = f"stopped after {run.max_steps} LLM steps"
