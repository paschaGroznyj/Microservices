"""Ключи внешних сервисов в профиле: прокси к auth_service /profile/secrets/*.

Общий модуль api_gateway и api_gateway_sigma. user_id берётся только из сессии
(get_user), из тела запроса — провайдер, имя и значение ключа. Значение ключа
gateway не логирует и назад не получает: auth_service отдаёт только last4 и даты.
"""
import json
import logging
import re
from typing import Callable

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

router = APIRouter()

_get_client: Callable | None = None
_auth_url: str = ""
_get_user: Callable | None = None
_chats_url: str = ""

MAX_BODY = 4096


def bind(*, get_client: Callable, auth_url: str, get_user: Callable, chats_url: str = "") -> None:
    global _get_client, _auth_url, _get_user, _chats_url
    _get_client = get_client
    _auth_url = auth_url.rstrip("/")
    _get_user = get_user
    _chats_url = (chats_url or "").rstrip("/")


async def _user_id(request: Request) -> int:
    user = await _get_user(request)
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return int(user["user_id"])


async def _body(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(status_code=413, detail="Слишком большой запрос")
    try:
        data = await request.json() if raw else {}
    except ValueError:
        raise HTTPException(status_code=400, detail="bad json")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="bad json")
    return data


async def _call(path: str, payload: dict):
    try:
        r = await _get_client().post(f"{_auth_url}/profile/secrets/{path}", json=payload, timeout=10.0)
    except httpx.RequestError as e:
        logging.warning(f"[secrets_gw] {path}: {type(e).__name__}")
        raise HTTPException(status_code=502, detail="Auth service unavailable")
    try:
        content = r.json()
    except ValueError:
        content = {"detail": "bad upstream response"}
    return JSONResponse(content=content, status_code=r.status_code,
                        headers={"Cache-Control": "no-store"})


def _pick(data: dict) -> dict:
    return {"provider": str(data.get("provider") or "")[:32],
            "name": str(data.get("name") or "default")[:32]}


@router.get("/api/profile/secrets")
async def secrets_list(request: Request):
    return await _call("list", {"user_id": await _user_id(request)})


@router.put("/api/profile/secrets")
async def secrets_set(request: Request):
    uid = await _user_id(request)
    data = await _body(request)
    secret = data.get("secret")
    if not isinstance(secret, str) or not secret.strip():
        raise HTTPException(status_code=400, detail="Пустой ключ")
    return await _call("set", {"user_id": uid, **_pick(data), "secret": secret})


@router.delete("/api/profile/secrets")
async def secrets_delete(request: Request):
    uid = await _user_id(request)
    data = await _body(request)
    return await _call("delete", {"user_id": uid, **_pick(data)})


# ── Ключ Cloud.ru личного TG/MAX-чата из веба (окно настроек чата → «Ключ Cloud.ru»).
# Та же строка vault, что пишет бот (chats_service messenger_secrets.chat_secret_name)
# и читает агент (media_key_owner → secret_name): user_id владельца, name "<tg|max>_<chat_id>".
CHAT_KEY_PROVIDER = "cloudru"
_PLATFORMS = {"tg", "max"}
_CID_RE = re.compile(r"^-?[0-9a-z_-]{1,29}$")


def chat_secret_name(platform: str, chat_id: str) -> str:
    cid = re.sub(r"[^0-9a-z_-]", "", str(chat_id).strip().lower())
    name = f"{platform}_{cid}"
    if not cid or len(name) > 32:
        raise HTTPException(status_code=400, detail="Некорректный chat_id")
    return name


async def _own_private_chat(uid: int, platform: str, chat_id: str) -> str:
    """Чат — активный личный чат этого пользователя. Иначе 404/400. Возвращает имя ключа."""
    if platform not in _PLATFORMS or not _CID_RE.match(str(chat_id).strip().lower()):
        raise HTTPException(status_code=404, detail="Чат не найден")
    if not _chats_url:
        raise HTTPException(status_code=503, detail="Chats service not configured")
    try:
        r = await _get_client().get(f"{_chats_url}/{platform}/chats",
                                    params={"added_by_user_id": uid}, timeout=10.0)
        chats = (r.json() or {}).get("chats") or [] if r.status_code == 200 else None
    except (httpx.RequestError, ValueError) as e:
        logging.warning(f"[secrets_gw] chat owner check: {type(e).__name__}")
        chats = None
    if chats is None:
        raise HTTPException(status_code=502, detail="Chats service unavailable")
    row = next((c for c in chats if str(c.get("chat_id")) == str(chat_id).strip()), None)
    if not row:
        raise HTTPException(status_code=404, detail="Чат не найден")
    if (row.get("chat_type") or "private") != "private":
        raise HTTPException(status_code=400, detail="Ключ можно задать только для личного чата")
    return chat_secret_name(platform, chat_id)


@router.get("/api/messengers/{platform}/chats/{chat_id}/key")
async def chat_key_get(platform: str, chat_id: str, request: Request):
    uid = await _user_id(request)
    name = await _own_private_chat(uid, platform, chat_id)
    resp = await _call("list", {"user_id": uid})
    if resp.status_code != 200:
        return resp
    items = json.loads(resp.body).get("items") or []
    it = next((i for i in items if i.get("provider") == CHAT_KEY_PROVIDER and i.get("name") == name), None)
    return JSONResponse(content={"item": it}, headers={"Cache-Control": "no-store"})


@router.put("/api/messengers/{platform}/chats/{chat_id}/key")
async def chat_key_set(platform: str, chat_id: str, request: Request):
    uid = await _user_id(request)
    data = await _body(request)
    secret = data.get("secret")
    if not isinstance(secret, str) or not secret.strip():
        raise HTTPException(status_code=400, detail="Пустой ключ")
    name = await _own_private_chat(uid, platform, chat_id)
    return await _call("set", {"user_id": uid, "provider": CHAT_KEY_PROVIDER, "name": name,
                               "secret": secret})


@router.delete("/api/messengers/{platform}/chats/{chat_id}/key")
async def chat_key_delete(platform: str, chat_id: str, request: Request):
    uid = await _user_id(request)
    name = await _own_private_chat(uid, platform, chat_id)
    return await _call("delete", {"user_id": uid, "provider": CHAT_KEY_PROVIDER, "name": name})
