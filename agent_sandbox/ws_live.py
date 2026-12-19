"""
Живые области чата: сводка для колец на скрепке и продление TTL.

  POST /workspaces/live            {"ids": [...]} — по каждой области: есть ли она,
                                   число файлов, объём, остаток TTL, закреплена ли
  POST /workspace/{id}/touch       продлить: TTL отсчитывается заново от «сейчас»

Закрепление и откреп — существующие POST/DELETE /workspace/{id}/keep (маркер .ws_hold).

app.py вызывает bind(...) и подключает router. Этот модуль app.py не импортирует.
"""
import asyncio
import os
import re
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import ws_quota

router = APIRouter()

_WS_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_IDS = 50
# Обход дерева ограничен: область с node_modules не должна вешать открытие чата.
MAX_WALK_FILES = int(os.getenv("WS_LIVE_MAX_WALK_FILES", "50000"))
# Повторное открытие того же чата не пересчитывает объём чаще раза в минуту.
SIZE_CACHE_SECONDS = float(os.getenv("WS_LIVE_SIZE_CACHE_SECONDS", "60"))

_hooks: dict = {}
_size_cache: dict[str, tuple[float, dict]] = {}


def bind(*, workspaces_dir, ttl_seconds, keep_marker, service_names, meta_dir,
         touch_workspace, notify_ttl, editor_notify):
    """Зависимости из app.py.

    workspaces_dir — callable без аргументов (тесты подменяют WORKSPACES_DIR после импорта)
    notify_ttl(workspace_id, is_permanent, ttl_hours, is_active) -> bool  (синхронная)
    editor_notify(workspace_id, event, data) -> None
    """
    _hooks.update(
        workspaces_dir=workspaces_dir, ttl_seconds=ttl_seconds, keep_marker=keep_marker,
        service_names=set(service_names), meta_dir=meta_dir,
        touch_workspace=touch_workspace, notify_ttl=notify_ttl, editor_notify=editor_notify,
    )


def _ws_path(workspace_id: str) -> str | None:
    if not _WS_ID_RE.match(workspace_id or ""):
        return None
    p = os.path.join(_hooks["workspaces_dir"](), workspace_id)
    return p if os.path.isdir(p) else None


def _read_ts(path: str) -> float | None:
    try:
        with open(path) as f:
            return float(f.read().strip())
    except (OSError, ValueError):
        return None


def _usage(ws_path: str) -> dict:
    """Файлы пользователя: без служебных .ws_meta/.home/.last_active/... в корне."""
    skip_root = _hooks["service_names"]
    meta = _hooks["meta_dir"]
    count = size = 0
    truncated = False
    for root, dirs, files in os.walk(ws_path):
        if root == ws_path:
            dirs[:] = [d for d in dirs if d not in skip_root]
            files = [f for f in files if f not in skip_root]
        else:
            dirs[:] = [d for d in dirs if d != meta]
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            count += 1
            size += st.st_size
        if count >= MAX_WALK_FILES:
            truncated = True
            break
    return {"file_count": count, "total_size_bytes": size, "truncated": truncated}


def _cached_usage(workspace_id: str, ws_path: str, fresh: bool = False) -> dict:
    now = time.monotonic()
    hit = _size_cache.get(workspace_id)
    if hit and not fresh and now - hit[0] < SIZE_CACHE_SECONDS:
        return hit[1]
    u = _usage(ws_path)
    _size_cache[workspace_id] = (now, u)
    return u


def info(workspace_id: str, fresh: bool = False) -> dict:
    ws_path = _ws_path(workspace_id)
    if ws_path is None:
        _size_cache.pop(workspace_id, None)
        return {"workspace_id": workspace_id, "exists": False}
    now = time.time()
    ttl = _hooks["ttl_seconds"]
    immortal = os.path.exists(os.path.join(ws_path, _hooks["keep_marker"]))
    ts = (_read_ts(os.path.join(ws_path, ".last_active"))
          or _read_ts(os.path.join(ws_path, ".created_at")) or now)
    remaining = None if immortal else max(0, int(ttl - max(0.0, now - ts)))
    return {
        "workspace_id": workspace_id,
        "exists": True,
        "immortal": immortal,
        "last_active": ts,
        "ttl_seconds": ttl,
        "remaining_seconds": remaining,
        **_cached_usage(workspace_id, ws_path, fresh=fresh),
        "usage": ws_quota.public_usage(workspace_id, ws_quota.ws_usage(ws_path, wait=False)),
    }


class LiveRequest(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=MAX_IDS)


@router.post("/workspaces/live")
async def live_endpoint(req: LiveRequest):
    ids = list(dict.fromkeys(i for i in req.ids if _WS_ID_RE.match(i or "")))
    items = await asyncio.to_thread(lambda: [info(i) for i in ids])
    return {"items": items}


@router.post("/workspace/{workspace_id}/touch")
async def touch_endpoint(workspace_id: str):
    """Продлить область: таймер TTL заново с полного срока, реестр chats_service в курсе."""
    if _ws_path(workspace_id) is None:
        raise HTTPException(status_code=404, detail="Workspace не найден")
    _hooks["touch_workspace"](workspace_id)
    data = await asyncio.to_thread(info, workspace_id)
    if not data.get("immortal"):
        ttl_h = max(1, int(_hooks["ttl_seconds"] // 3600))
        await asyncio.to_thread(_hooks["notify_ttl"], workspace_id, False, ttl_h, True)
        _hooks["editor_notify"](workspace_id, "ttl", {"permanent": False})
    return data
