"""HTTP-клиент tool-bridge адаптера бенчмарка.

Протокол (JSON, Authorization: Bearer <token>):
  POST /exec   {command, cwd?, timeout_sec?} -> {return_code, stdout, stderr}
  POST /read   {path}                        -> {content} | 4xx {error}
  POST /write  {path, content}               -> {ok: true}
Токен выдаётся адаптером на один прогон и открывает только его среду задачи.
"""
from __future__ import annotations

import httpx


class BridgeError(RuntimeError):
    pass


class BridgeClient:
    def __init__(self, base_url: str, token: str, *, client: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url, headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0, read=None))
        self._own = client is None
        if client is not None:
            client.headers["Authorization"] = f"Bearer {token}"

    async def _post(self, path: str, payload: dict, timeout: float | None) -> dict:
        try:
            r = await self._client.post(path, json=payload, timeout=timeout)
        except httpx.HTTPError as e:
            raise BridgeError(f"bridge unreachable: {type(e).__name__}: {e}") from e
        try:
            data = r.json()
        except ValueError:
            data = {"error": r.text[:500]}
        if r.status_code >= 400:
            raise BridgeError(data.get("error") or f"bridge HTTP {r.status_code}")
        return data

    async def exec(self, command: str, cwd: str | None = None, timeout_sec: int | None = None) -> dict:
        # HTTP-таймаут чуть больше таймаута команды: его соблюдает сама среда
        http_t = (timeout_sec + 30) if timeout_sec else None
        return await self._post("/exec", {"command": command, "cwd": cwd,
                                          "timeout_sec": timeout_sec}, http_t)

    async def read(self, path: str) -> str:
        return (await self._post("/read", {"path": path}, 120))["content"]

    async def write(self, path: str, content: str) -> None:
        await self._post("/write", {"path": path, "content": content}, 120)

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()
