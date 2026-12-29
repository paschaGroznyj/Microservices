"""AuGent как custom agent Harbor (BaseAgent: цикл агента вне среды задачи).

Запуск:
  export AUGENT_EVAL_TOKEN=...           # = EVAL_API_TOKEN в agent_service
  harbor run -t hello-world/hello-world \
      -a augent_harbor:AuGentAgent -m <модель из models_config.yaml> \
      --ak augent_url=http://127.0.0.1:9001 \
      --ak bridge_host=172.18.0.1        # IP хоста, видимый из контейнера agent_service

Модель: -m принимает тег, алиас или имя модели провайдера из нашего реестра;
префикс провайдера Harbor (augent/<тег>) отбрасывается. Неизвестная модель — ошибка,
без тихой подмены на модель по умолчанию.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

import httpx

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from .bridge import BridgeServer

TERMINAL = {"completed", "failed", "cancelled", "timeout", "max_steps"}


class AuGentAgent(BaseAgent):
    SUPPORTS_ATIF = True

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        augent_url: str | None = None,
        bridge_host: str | None = None,
        bridge_public_host: str | None = None,
        reasoning_level: str | None = None,
        max_steps: int | str = 100,
        run_timeout_sec: float | str = 3600,
        poll_interval_sec: float | str = 2.0,
        **kwargs,
    ):
        super().__init__(logs_dir=logs_dir, model_name=model_name, **kwargs)
        env = lambda k, d=None: self._extra_env.get(k) or os.environ.get(k) or d  # noqa: E731
        self.augent_url = (augent_url or env("AUGENT_URL", "http://127.0.0.1:9001")).rstrip("/")
        # где слушает bridge (на хосте) и по какому адресу его видит agent_service
        self.bridge_host = bridge_host or env("AUGENT_BRIDGE_HOST", "127.0.0.1")
        self.bridge_public_host = bridge_public_host or env("AUGENT_BRIDGE_PUBLIC_HOST") or self.bridge_host
        self.reasoning_level = reasoning_level or env("AUGENT_REASONING_LEVEL")
        self.max_steps = int(max_steps)
        self.run_timeout_sec = float(run_timeout_sec)
        self.poll_interval_sec = float(poll_interval_sec)
        self.eval_token = env("AUGENT_EVAL_TOKEN")

    @staticmethod
    def name() -> str:
        return "augent"

    def version(self) -> str:
        return "0.1.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        # В среду задачи ничего не ставим: цикл агента живёт в agent_service.
        if not self.eval_token:
            raise RuntimeError("AUGENT_EVAL_TOKEN is not set (--ae AUGENT_EVAL_TOKEN=... or env)")

    def _model_for_augent(self) -> str | None:
        if not self.model_name:
            return None
        # Harbor пишет модели как provider/name; наш тег — без префикса augent/
        m = self.model_name
        return m.split("/", 1)[1] if m.startswith("augent/") else m

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        bridge_token = secrets.token_urlsafe(32)
        headers = {"Authorization": f"Bearer {self.eval_token}"}
        async with BridgeServer(environment, bridge_token, host=self.bridge_host) as bridge, \
                httpx.AsyncClient(base_url=self.augent_url, headers=headers, timeout=30) as http:
            r = await http.post("/eval/runs", json={
                "instruction": instruction,
                "model": self._model_for_augent(),
                "reasoning_level": self.reasoning_level,
                "max_steps": self.max_steps,
                "timeout_sec": self.run_timeout_sec,
                "bridge_url": f"http://{self.bridge_public_host}:{bridge.port}",
                "bridge_token": bridge_token,
            })
            if r.status_code != 200:
                raise RuntimeError(f"AuGent rejected the run: HTTP {r.status_code} {r.text[:500]}")
            run_id = r.json()["run_id"]
            self.logger.info("AuGent eval run %s, bridge port %s", run_id, bridge.port)
            state: dict[str, Any] = {}
            try:
                deadline = time.monotonic() + self.run_timeout_sec + 60
                while True:
                    await asyncio.sleep(self.poll_interval_sec)
                    g = await http.get(f"/eval/runs/{run_id}")
                    g.raise_for_status()
                    state = g.json()
                    if state["status"] in TERMINAL:
                        break
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"AuGent run {run_id} did not finish in time")
            except BaseException:
                # таймаут/отмена Harbor (CancelledError) должны остановить прогон и в agent_service
                try:
                    await asyncio.shield(http.post(f"/eval/runs/{run_id}/cancel"))
                except BaseException:  # noqa: BLE001
                    pass
                raise
            finally:
                await self._save(http, run_id, state, context, bridge.stats)
        if state.get("status") not in ("completed", "max_steps"):
            raise RuntimeError(f"AuGent run {run_id} ended with {state.get('status')}: {state.get('error')}")

    async def _save(self, http: httpx.AsyncClient, run_id: str, state: dict,
                    context: AgentContext, bridge_stats: dict) -> None:
        try:
            g = await asyncio.shield(http.get(f"/eval/runs/{run_id}", params={"trajectory": 1}))
            full = g.json() if g.status_code == 200 else state
        except BaseException:  # noqa: BLE001
            full = state
        if not full:
            return
        traj = full.pop("trajectory", None)
        if traj:
            (self.logs_dir / "trajectory.json").write_text(json.dumps(traj, ensure_ascii=False, indent=2))
        u = full.get("usage") or {}
        # Harbor: n_input_tokens включает кэш; у нас input_tokens — тоже полный prompt
        context.n_input_tokens = int(u.get("input_tokens") or 0)
        context.n_cache_tokens = int(u.get("cache_read_tokens") or 0)
        context.n_output_tokens = int(u.get("output_tokens") or 0)
        context.metadata = {**(context.metadata or {}), "augent": {
            "run_id": run_id, "status": full.get("status"), "error": full.get("error"),
            "model": full.get("model"), "model_name": full.get("model_name"),
            "llm_calls": full.get("llm_calls"), "tool_calls": full.get("tool_calls"),
            "duration_sec": full.get("duration_sec"), "bridge_calls": bridge_stats,
            "final_message": full.get("final_message"),
        }}
        (self.logs_dir / "augent_run.json").write_text(json.dumps(full, ensure_ascii=False, indent=2))
