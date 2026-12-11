"""Аватары пользователей: прокси в chats_service (app/avatars.py).

  POST   /api/profile/avatar              сырое тело картинки → своё фото (user_id из сессии)
  DELETE /api/profile/avatar              убрать своё фото
  GET    /api/avatars?ids=1,2,3           адреса фото пачкой (только у кого фото есть)
  GET    /api/avatars/{user_id}/{sha}.webp  картинка; адрес меняется вместе с фото → кэш immutable

Все маршруты только для вошедших. Общий модуль api_gateway и api_gateway_sigma (gw_shared/).
"""
import logging
import re
from typing import Callable

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

router = APIRouter()

MAX_BYTES = 10 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
IMG_HEADERS = {"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
_IDS_RE = re.compile(r"^[0-9]{1,10}(,[0-9]{1,10}){0,99}$")
_SHA_RE = re.compile(r"^[0-9a-f]{10}$")

_get_client: Callable | None = None
_chats_url = ""
_get_user: Callable | None = None


def bind(*, get_client: Callable, chats_url: str, get_user: Callable) -> None:
    global _get_client, _chats_url, _get_user
    _get_client = get_client
    _chats_url = chats_url.rstrip("/")
    _get_user = get_user


async def _me(request: Request) -> int:
    user = await _get_user(request)
    if not user or user.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return int(user["user_id"])


def _detail(r) -> str:
    try:
        return str(r.json().get("detail") or "")
    except Exception:
        return ""


async def _call(method: str, url: str, **kw):
    try:
        return await _get_client().request(method, url, timeout=30.0, **kw)
    except httpx.RequestError as e:
        logging.warning(f"[avatars_gw] {method} {url}: {e}")
        raise HTTPException(status_code=502, detail="Chats service unreachable")


@router.post("/api/profile/avatar")
async def upload_my_avatar(request: Request):
    uid = await _me(request)
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype not in IMAGE_TYPES:
        raise HTTPException(status_code=415, detail="Нужна картинка JPG, PNG, WebP или GIF")
    if int(request.headers.get("content-length") or 0) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Файл больше 10 МБ")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="Файл больше 10 МБ")
    if not body:
        raise HTTPException(status_code=400, detail="Пустой файл")
    r = await _call("POST", f"{_chats_url}/avatars/{uid}", content=bytes(body), headers={"Content-Type": ctype})
    if r.status_code in (400, 413):
        raise HTTPException(status_code=r.status_code, detail=_detail(r) or "Не удалось обработать картинку")
    if r.status_code != 200:
        logging.warning(f"[avatars_gw] upload {uid}: HTTP {r.status_code}")
        raise HTTPException(status_code=502, detail="Не удалось сохранить фото")
    return Response(content=r.content, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.delete("/api/profile/avatar")
async def delete_my_avatar(request: Request):
    uid = await _me(request)
    r = await _call("DELETE", f"{_chats_url}/avatars/{uid}")
    if r.status_code != 200:
        logging.warning(f"[avatars_gw] delete {uid}: HTTP {r.status_code}")
        raise HTTPException(status_code=502, detail="Не удалось удалить фото")
    return {"ok": True}


@router.get("/api/avatars")
async def list_avatars(request: Request, ids: str = Query("", max_length=1100)):
    await _me(request)
    if not ids:
        return Response(content=b'{"avatars":{}}', media_type="application/json")
    if not _IDS_RE.match(ids):
        raise HTTPException(status_code=422, detail="ids: до 100 чисел через запятую")
    r = await _call("GET", f"{_chats_url}/avatars", params={"ids": ids})
    if r.status_code != 200:
        logging.warning(f"[avatars_gw] list: HTTP {r.status_code}")
        raise HTTPException(status_code=502, detail="Chats service error")
    # короткий кэш: свежая смена фото другим человеком видна через минуту
    return Response(content=r.content, media_type="application/json", headers={"Cache-Control": "private, max-age=60"})


@router.get("/api/avatars/{user_id}/{sha}.webp")
async def avatar_image(user_id: int, sha: str, request: Request):
    await _me(request)
    if user_id <= 0 or not _SHA_RE.match(sha):
        raise HTTPException(status_code=404, detail="Фото не найдено")
    r = await _call("GET", f"{_chats_url}/avatars/{user_id}/{sha}.webp")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Фото не найдено")
    if r.status_code != 200 or not r.content or not r.headers.get("content-type", "").startswith("image/webp"):
        logging.warning(f"[avatars_gw] image {user_id}/{sha}: HTTP {r.status_code}")
        raise HTTPException(status_code=502, detail="Chats service error")
    return Response(content=r.content, media_type="image/webp", headers=IMG_HEADERS)
