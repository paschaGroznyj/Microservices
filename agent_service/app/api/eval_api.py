"""Eval API: запуск агента на задачах бенчмарка (адаптер Harbor и т. п.).

  POST /eval/runs                 {instruction, model?, reasoning_level?, max_steps?,
                                   timeout_sec?, bridge_url, bridge_token} -> {run_id, status, model}
  GET  /eval/runs/{run_id}        состояние, финальный ответ, usage; ?trajectory=1 — ATIF
  POST /eval/runs/{run_id}/cancel остановить прогон

Выключено, пока не задан EVAL_API_TOKEN (все маршруты отвечают 404).
Вызывающий передаёт Authorization: Bearer <EVAL_API_TOKEN>. Порт agent_service
проброшен только на 127.0.0.1 хоста, gateway эти маршруты не проксирует.
"""
from __future__ import annotations

import hmac
import os
from urllib.parse import urlparse

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from agent.eval.runner import EvalError, EvalRunManager

eval_router = APIRouter(prefix="/eval")
_manager: EvalRunManager | None = None


def set_manager(manager: EvalRunManager | None) -> None:
    global _manager
    _manager = manager


def _auth(authorization: str | None) -> EvalRunManager:
    token = os.environ.get("EVAL_API_TOKEN", "").strip()
    if not token or _manager is None:
        raise HTTPException(404, "Not Found")
    got = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got.encode(), token.encode()):
        raise HTTPException(401, "invalid eval token")
    return _manager


class EvalRunRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=200_000)
    model: str | None = None
    reasoning_level: str | None = None
    max_steps: int = Field(default=100, ge=1, le=1000)
    timeout_sec: float = Field(default=3600, gt=0, le=6 * 3600)
    bridge_url: str
    bridge_token: str = Field(min_length=16, max_length=512)


@eval_router.post("/runs")
async def create_run(req: EvalRunRequest, authorization: str | None = Header(default=None)):
    manager = _auth(authorization)
    u = urlparse(req.bridge_url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(400, "bridge_url must be http(s)://host:port")
    try:
        run = manager.start(
            instruction=req.instruction, model=req.model, bridge_url=req.bridge_url,
            bridge_token=req.bridge_token, max_steps=req.max_steps,
            timeout_sec=req.timeout_sec, reasoning_level=req.reasoning_level,
        )
    except EvalError as e:
        raise HTTPException(400, str(e))
    return {"run_id": run.run_id, "status": run.status, "model": run.model_tag}


@eval_router.get("/runs/{run_id}")
async def get_run(run_id: str, trajectory: bool = False,
                  authorization: str | None = Header(default=None)):
    run = _auth(authorization).get(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run.snapshot(with_trajectory=trajectory)


@eval_router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, authorization: str | None = Header(default=None)):
    run = await _auth(authorization).cancel(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run.snapshot()
