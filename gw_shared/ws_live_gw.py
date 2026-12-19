"""Живые области чата: кольца на скрепке и меню «Области чата».

Общий модуль api_gateway и api_gateway_sigma. user_id только из сессии.
Реестр «область → юзер, чат» — chats_service (editor_workspaces), живость, объём
и таймер — agent_sandbox (реестр помнит только время создания).

  GET    /api/chats/{chat_id}/workspaces/live              — области чата, ближайшие к удалению первыми
  POST   /api/chats/{chat_id}/workspaces/{wid}/extend      — продлить до полного TTL
  POST   /api/chats/{chat_id}/workspaces/{wid}/keep        — закрепить (маркер .ws_hold)
  DELETE /api/chats/{chat_id}/workspaces/{wid}/keep        — открепить, таймер с полного TTL
  DELETE /api/chats/{chat_id}/workspaces/{wid}             — удалить область вместе с файлами
"""
import logging
import os
import re
from typing import Callable
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)
router = APIRouter()

_get_client: Callable | None = None
_chats_url = ""
_sandbox_url = ""
_get_user: Callable | None = None

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CHAT_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def bind(*, get_client: Callable, chats_url: str, sandbox_url: str, get_user: Callable) -> None:
    global _get_client, _chats_url, _sandbox_url, _get_user
    _get_client = get_client
    _chats_url = chats_url.rstrip("/")
    _sandbox_url = sandbox_url.rstrip("/")
    _get_user = get_user


def _sbh() -> dict:
    t = os.environ.get("SANDBOX_API_TOKEN", "")
    return {"X-Sandbox-Token": t} if t else {}


def _ok(data) -> JSONResponse:
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


async def _user_id(request: Request) -> int:
    user = await _get_user(request)
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return int(user["user_id"])


def _check_ids(chat_id: str, wid: str | None = None) -> None:
    if not _CHAT_RE.match(chat_id or ""):
        raise HTTPException(status_code=400, detail="Некорректный chat_id")
    if wid is not None and not _ID_RE.match(wid or ""):
        raise HTTPException(status_code=400, detail="Некорректный workspace_id")


async def _registry(user_id: int, chat_id: str) -> list[dict]:
    try:
        r = await _get_client().get(f"{_chats_url}/editor/workspaces/by_chat",
                                    params={"user_id": user_id, "chat_id": chat_id})
    except httpx.HTTPError as e:
        logger.warning("ws_live: реестр недоступен: %s", e)
        raise HTTPException(status_code=502, detail="Реестр областей недоступен")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Реестр областей недоступен")
    return [w for w in (r.json().get("workspaces") or []) if _ID_RE.match(str(w.get("workspace_id") or ""))]


async def _sandbox(method: str, path: str, **kw) -> httpx.Response:
    try:
        return await _get_client().request(method, f"{_sandbox_url}{path}", headers=_sbh(), **kw)
    except httpx.HTTPError as e:
        logger.warning("ws_live: песочница недоступна: %s", e)
        raise HTTPException(status_code=502, detail="Песочница недоступна")


_USAGE_FIELDS = (
    "workspace_id", "used_bytes", "limit_bytes", "files_bytes", "docker_bytes",
    "warning_ratio", "approximate", "warning", "error",
)


def _public_usage(usage) -> dict | None:
    if not isinstance(usage, dict):
        return None
    return {key: usage[key] for key in _USAGE_FIELDS if key in usage}


def _item(reg: dict, live: dict, chat_id: str) -> dict:
    wid = live["workspace_id"]
    return {
        "workspace_id": wid,
        "title": reg.get("title") or wid,
        "file_count": live.get("file_count", 0),
        "total_size_bytes": live.get("total_size_bytes", 0),
        "usage": _public_usage(live.get("usage")),
        "truncated": bool(live.get("truncated")),
        "immortal": bool(live.get("immortal")),
        "remaining_seconds": live.get("remaining_seconds"),
        "ttl_seconds": live.get("ttl_seconds"),
        "editor_url": f"/editor?chat_id={quote(chat_id, safe='')}&workspace_id={quote(wid, safe='')}",
    }


def _sort_key(it: dict):
    return (1, 0) if it["immortal"] else (0, it["remaining_seconds"] or 0)


@router.get("/api/chats/{chat_id}/workspaces/live")
async def live(chat_id: str, request: Request):
    uid = await _user_id(request)
    _check_ids(chat_id)
    reg = await _registry(uid, chat_id)
    if not reg:
        return _ok({"chat_id": chat_id, "items": []})
    by_id = {str(w["workspace_id"]): w for w in reg}
    r = await _sandbox("POST", "/workspaces/live", json={"ids": list(by_id)})
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Песочница: сводка недоступна")
    items = [_item(by_id.get(x["workspace_id"], {}), x, chat_id)
             for x in (r.json().get("items") or []) if x.get("exists")]
    items.sort(key=_sort_key)
    return _ok({"chat_id": chat_id, "items": items})


async def _owned(request: Request, chat_id: str, wid: str) -> dict:
    """Действие только над областью этого юзера и этого чата."""
    uid = await _user_id(request)
    _check_ids(chat_id, wid)
    for w in await _registry(uid, chat_id):
        if str(w["workspace_id"]) == wid:
            return w
    raise HTTPException(status_code=403, detail="Область не принадлежит чату")


async def _fresh(reg: dict, chat_id: str, wid: str) -> JSONResponse:
    r = await _sandbox("POST", f"/workspace/{wid}/touch")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Область уже удалена")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Песочница: продление не удалось")
    return _ok({"item": _item(reg, r.json(), chat_id)})


@router.post("/api/chats/{chat_id}/workspaces/{wid}/extend")
async def extend(chat_id: str, wid: str, request: Request):
    reg = await _owned(request, chat_id, wid)
    return await _fresh(reg, chat_id, wid)


@router.post("/api/chats/{chat_id}/workspaces/{wid}/keep")
async def keep(chat_id: str, wid: str, request: Request):
    reg = await _owned(request, chat_id, wid)
    r = await _sandbox("POST", f"/workspace/{wid}/keep")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Область уже удалена")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Песочница: закрепление не удалось")
    # touch отдаёт свежую сводку; у закреплённой области таймер не идёт
    return await _fresh(reg, chat_id, wid)


@router.delete("/api/chats/{chat_id}/workspaces/{wid}/keep")
async def unkeep(chat_id: str, wid: str, request: Request):
    reg = await _owned(request, chat_id, wid)
    r = await _sandbox("DELETE", f"/workspace/{wid}/keep")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Область уже удалена")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Песочница: открепление не удалось")
    # Без touch область, простоявшая закреплённой дольше TTL, удалилась бы при ближайшей очистке.
    return await _fresh(reg, chat_id, wid)


@router.delete("/api/chats/{chat_id}/workspaces/{wid}")
async def remove(chat_id: str, wid: str, request: Request):
    """Удалить область вместе с файлами. Права — только своя область этого чата.

    Песочница сносит каталог и деактивирует запись в реестре (is_active = FALSE),
    поэтому повторный вызов вернёт 404 «Область уже удалена».
    """
    await _owned(request, chat_id, wid)
    r = await _sandbox("DELETE", f"/workspace/{wid}")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Область уже удалена")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Песочница: удаление не удалось")
    return _ok({"deleted": wid, "chat_id": chat_id})
