"""events_gw.py — события ивентов и праздников в гейтвее (сейчас «Итоги года»).

  POST /api/events  {"type": "year_review_2026", "action": "open"|"final"|"pdf", "meta": {...}}
  POST /api/snowmen  без тела — собран снеговик в снеге над профилем (start-snow.js)

Прокси в chats_service POST /events и POST /snowmen: user_id гейтвей подставляет
сам из сессии, наружу id не принимаем. Допустимые типы и действия проверяет chats_service
(chats_service/app/events.py). Клиент шлёт и забывает: ошибка записи на работу
страницы не влияет.

Модуль одинаково кладётся в api_gateway и api_gateway_sigma, транспорт — через bind():
  http_client      httpx.AsyncClient
  chats_url        базовый url chats_service
  get_current_user(request) -> dict | None
"""
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)
router = APIRouter()

_http = None
_chats_url = ""
_get_current_user = None


def bind(http_client, chats_url: str, get_current_user) -> None:
    global _http, _chats_url, _get_current_user
    _http, _chats_url, _get_current_user = http_client, chats_url.rstrip("/"), get_current_user


class EventBody(BaseModel):
    type: str = Field(..., max_length=64)
    action: str = Field(..., max_length=16)
    meta: dict | None = None


@router.post("/api/events")
async def post_event(request: Request, body: EventBody):
    if _http is None or _get_current_user is None:
        raise HTTPException(status_code=503, detail="events not ready")
    user = await _get_current_user(request)
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    payload = {"user_id": int(user["user_id"]), "type": body.type, "action": body.action, "meta": body.meta}
    try:
        response = await _http.post(f"{_chats_url}/events", json=payload, timeout=5.0)
    except Exception as e:
        logger.error(f"events: chats_service failed: {e!r}")
        raise HTTPException(status_code=502, detail="Chats service error")
    if response.status_code == 200:
        return {"ok": True}
    if response.status_code in (400, 422):
        raise HTTPException(status_code=400, detail="Bad event")
    logger.error(f"events: chats_service {response.status_code}: {response.text[:200]}")
    raise HTTPException(status_code=502, detail="Chats service error")


@router.post("/api/snowmen")
async def post_snowman(request: Request):
    """Одна строка в snow.snowmen; когда слать, решает клиент (countNewSnowman)."""
    if _http is None or _get_current_user is None:
        raise HTTPException(status_code=503, detail="events not ready")
    user = await _get_current_user(request)
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        response = await _http.post(f"{_chats_url}/snowmen", json={"user_id": int(user["user_id"])}, timeout=5.0)
    except Exception as e:
        logger.error(f"snowmen: chats_service failed: {e!r}")
        raise HTTPException(status_code=502, detail="Chats service error")
    if response.status_code == 200:
        return {"ok": True}
    logger.error(f"snowmen: chats_service {response.status_code}: {response.text[:200]}")
    raise HTTPException(status_code=502, detail="Chats service error")
