"""Ник из профиля (users.display_name): прокси к auth_service /profile/display-name/*.

Общий модуль api_gateway и api_gateway_sigma (шаблон и static у них общие).
user_id берётся только из сессии, в теле лишь сам ник. get_display_name()
нужен отправке сообщений: ник идёт в шапку агенту и в общий чат.
"""
import logging
from typing import Callable, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

router = APIRouter()
logger = logging.getLogger(__name__)

_get_client: Callable | None = None
_auth_url: str = ""
_get_user: Callable | None = None

NO_STORE = {"Cache-Control": "no-store"}
AUTH_DOWN = "Сервис авторизации не отвечает. Попробуйте через минуту"


def bind(*, get_client: Callable, auth_url: str, get_user: Callable) -> None:
    global _get_client, _auth_url, _get_user
    _get_client = get_client
    _auth_url = auth_url.rstrip("/")
    _get_user = get_user


async def get_display_name(user: Optional[dict]) -> Optional[str]:
    """Ник пользователя или None. Ошибка auth_service не мешает отправке сообщения."""
    uid = user.get("user_id") if user else None
    if type(uid) is not int or uid <= 0 or _get_client is None:
        return None
    try:
        r = await _get_client().post(f"{_auth_url}/profile/display-name/get",
                                     json={"user_id": uid}, timeout=3.0)
        if r.status_code == 200:
            return (r.json() or {}).get("display_name") or None
        logger.warning("display-name/get: %s для user_id=%s", r.status_code, uid)
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("display-name/get недоступен: %s", type(e).__name__)
    return None


class DisplayNameBody(BaseModel):
    display_name: Optional[str] = Field(None, max_length=200)


@router.post("/api/profile/display-name")
async def set_display_name(body: DisplayNameBody, request: Request):
    """Ставит ник; пустая строка или null сбрасывает его (тогда показываем username)."""
    user = await _get_user(request)
    if not user or type(user.get("user_id")) is not int:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        r = await _get_client().post(f"{_auth_url}/profile/display-name/set",
                                     json={"user_id": user["user_id"], "display_name": body.display_name},
                                     timeout=10.0)
        content = r.json()
    except (httpx.RequestError, ValueError) as e:
        logger.warning("display-name/set: %s", type(e).__name__)
        return JSONResponse({"detail": AUTH_DOWN}, status_code=502, headers=NO_STORE)
    if r.status_code >= 500:
        return JSONResponse({"detail": AUTH_DOWN}, status_code=502, headers=NO_STORE)
    return JSONResponse(content=content, status_code=r.status_code, headers=NO_STORE)
