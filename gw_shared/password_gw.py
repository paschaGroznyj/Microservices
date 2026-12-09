"""Смена пароля в профиле: прокси к auth_service /profile/password/*.

Общий модуль api_gateway и api_gateway_sigma. user_id берётся только из сессии
(get_user), из тела — текущий и новый пароль. С заголовками Authentik
текущий пароль не нужен, а Authentik-аккаунт может задать пароль впервые. Пароли gateway не логирует.
Ответ ошибки — {detail, code, field}: user-password.js подсвечивает поле.
"""
import json
import logging
from typing import Callable

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

router = APIRouter()

_get_client: Callable | None = None
_auth_url: str = ""
_get_user: Callable | None = None

MAX_BODY = 1024
NO_STORE = {"Cache-Control": "no-store"}
AUTH_DOWN = "Сервис авторизации не отвечает. Попробуйте через минуту"


def bind(*, get_client: Callable, auth_url: str, get_user: Callable) -> None:
    global _get_client, _auth_url, _get_user
    _get_client = get_client
    _auth_url = auth_url.rstrip("/")
    _get_user = get_user


async def _session(request: Request) -> tuple[int, bool]:
    """(user_id, sso). sso — пользователь пришёл с заголовками Authentik
    (get_user вернул source="authentik"): личность подтвердил SSO, текущий пароль не нужен."""
    user = await _get_user(request)
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return int(user["user_id"]), user.get("source") == "authentik"


def _err(status: int, detail: str, code: str, field: str | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail, "code": code, "field": field},
                        status_code=status, headers=NO_STORE)


async def _call(path: str, payload: dict) -> JSONResponse:
    try:
        r = await _get_client().post(f"{_auth_url}/profile/password/{path}", json=payload, timeout=15.0)
    except httpx.RequestError as e:
        logging.warning(f"[password_gw] {path}: {type(e).__name__}")
        return _err(502, AUTH_DOWN, "auth_down")
    if r.status_code >= 500:
        return _err(502, AUTH_DOWN, "auth_down")
    try:
        content = r.json()
    except ValueError:
        return _err(502, AUTH_DOWN, "auth_down")
    return JSONResponse(content=content, status_code=r.status_code, headers=NO_STORE)


@router.get("/api/profile/password")
async def password_status(request: Request):
    uid, sso = await _session(request)
    return await _call("status", {"user_id": uid, "sso": sso})


@router.post("/api/profile/password")
async def password_change(request: Request):
    uid, sso = await _session(request)
    # Только JSON: чужой сайт не пришлёт application/json с cookie без CORS-preflight
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        return _err(415, "Нужен JSON", "bad_content_type")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return _err(413, "Слишком большой запрос", "too_large")
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return _err(400, "bad json", "bad_json")
    new = data.get("new_password")
    if not isinstance(new, str) or not new:
        return _err(400, "Введите новый пароль", "new_required", "new_password")
    if sso:
        # Текущий пароль не пересылаем и не проверяем: вход подтвердил Authentik
        return await _call("change", {"user_id": uid, "sso": True, "new_password": new})
    current = data.get("current_password")
    if not isinstance(current, str) or not current:
        return _err(400, "Введите текущий пароль", "current_required", "current_password")
    return await _call("change", {"user_id": uid, "current_password": current, "new_password": new})
