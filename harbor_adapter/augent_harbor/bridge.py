"""Tool-bridge: HTTP-сервер на хосте, через который agent_service работает
со средой задачи Harbor. Один сервер и один токен на прогон.

  POST /exec  {command, cwd?, timeout_sec?} -> {return_code, stdout, stderr}
  POST /read  {path}                        -> {content}
  POST /write {path, content}               -> {ok}
"""
from __future__ import annotations

import asyncio
import hmac
import shlex
import socket
import tempfile
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

MAX_OUTPUT_CHARS = 200_000
MAX_FILE_BYTES = 5 * 1024 * 1024


def _cut(s: str | None) -> str:
    s = s or ""
    if len(s) <= MAX_OUTPUT_CHARS:
        return s
    half = MAX_OUTPUT_CHARS // 2
    return f"{s[:half]}\n... [{len(s) - MAX_OUTPUT_CHARS} chars truncated by bridge] ...\n{s[-half:]}"


def build_app(environment: Any, token: str, stats: dict) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    expected = f"Bearer {token}".encode()

    @app.middleware("http")
    async def _auth(request: Request, call_next):
        got = (request.headers.get("authorization") or "").encode()
        if not hmac.compare_digest(got, expected):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)

    @app.post("/exec")
    async def exec_(body: dict):
        cmd = body.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            return JSONResponse({"error": "command is required"}, status_code=400)
        stats["exec"] = stats.get("exec", 0) + 1
        try:
            r = await environment.exec(cmd, cwd=body.get("cwd") or None,
                                       timeout_sec=body.get("timeout_sec") or None)
        except RuntimeError as e:  # docker-среда так сообщает о таймауте
            return {"return_code": 124, "stdout": "", "stderr": str(e)}
        return {"return_code": r.return_code, "stdout": _cut(r.stdout), "stderr": _cut(r.stderr)}

    @app.post("/read")
    async def read(body: dict):
        path = body.get("path")
        if not isinstance(path, str) or not path:
            return JSONResponse({"error": "path is required"}, status_code=400)
        stats["read"] = stats.get("read", 0) + 1
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "f"
            try:
                await environment.download_file(path, local)
            except Exception as e:  # noqa: BLE001
                return JSONResponse({"error": f"cannot read {path}: {e}"}, status_code=404)
            if not local.is_file():
                return JSONResponse({"error": f"not a file: {path}"}, status_code=404)
            data = local.read_bytes()
        if len(data) > MAX_FILE_BYTES:
            return JSONResponse({"error": f"{path} is {len(data)} bytes, limit {MAX_FILE_BYTES}; use bash (head/sed)"},
                                status_code=413)
        return {"content": data.decode("utf-8", errors="replace")}

    @app.post("/write")
    async def write(body: dict):
        path, content = body.get("path"), body.get("content")
        if not isinstance(path, str) or not path or not isinstance(content, str):
            return JSONResponse({"error": "path and content are required"}, status_code=400)
        stats["write"] = stats.get("write", 0) + 1
        parent = str(Path(path).parent)
        if parent not in ("", "."):
            await environment.exec(f"mkdir -p {shlex.quote(parent)}", timeout_sec=30)
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / "f"
            local.write_text(content, encoding="utf-8")
            try:
                await environment.upload_file(local, path)
            except Exception as e:  # noqa: BLE001
                return JSONResponse({"error": f"cannot write {path}: {e}"}, status_code=400)
        return {"ok": True}

    return app


class BridgeServer:
    """uvicorn в том же event loop, что и Harbor; порт выбирает ОС."""

    def __init__(self, environment: Any, token: str, host: str = "127.0.0.1", port: int = 0):
        self.stats: dict = {}
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self.host, self.port = self._sock.getsockname()[:2]
        cfg = uvicorn.Config(build_app(environment, token, self.stats), log_level="warning",
                             access_log=False, lifespan="off")
        self._server = uvicorn.Server(cfg)
        self._server.install_signal_handlers = lambda: None  # сигналы — дело Harbor
        self._task: asyncio.Task | None = None

    async def __aenter__(self) -> "BridgeServer":
        self._task = asyncio.create_task(self._server.serve(sockets=[self._sock]))
        for _ in range(200):
            if self._server.started:
                break
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *exc) -> None:
        self._server.should_exit = True
        if self._task:
            try:
                await asyncio.wait_for(self._task, 10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
        self._sock.close()
