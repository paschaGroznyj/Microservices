"""year_review_gw.py — итоги года пользователя в гейтвее.

  GET /api/year-review?year=2026

Прокси в chats_service GET /year-review: user_id гейтвей подставляет сам из
сессии (страница итогов открывается только про себя), наружу id не принимаем.
Ответ модуля chats_service отдаётся как есть — контракт описан в
chats_service/app/year_review.py.

Модуль одинаково кладётся в api_gateway и api_gateway_sigma: у гейтвеев разные
контексты сборки, транспорт передаётся через bind().
  http_client      httpx.AsyncClient
  chats_url        базовый url chats_service
  get_current_user(request) -> dict | None
"""
import logging

from fastapi import APIRouter, HTTPException, Query, Request

logger = logging.getLogger(__name__)
router = APIRouter()

_http = None
_chats_url = ""
_get_current_user = None


def bind(http_client, chats_url: str, get_current_user) -> None:
    global _http, _chats_url, _get_current_user
    _http, _chats_url, _get_current_user = http_client, chats_url.rstrip("/"), get_current_user


@router.get("/api/year-review")
async def year_review(request: Request, year: int | None = Query(None, ge=2020, le=2100)):
    """Итоги года для текущего пользователя. Ответ — как у chats_service."""
    if _http is None or _get_current_user is None:
        raise HTTPException(status_code=503, detail="year review not ready")
    user = await _get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    params = {"user_id": user["user_id"]}
    if year is not None:
        params["year"] = int(year)
    try:
        response = await _http.get(f"{_chats_url}/year-review", params=params, timeout=20.0)
    except Exception as e:
        logger.error(f"year_review: chats_service failed: {e!r}")
        raise HTTPException(status_code=502, detail="Chats service error")
    if response.status_code == 200:
        return response.json()
    if response.status_code in (400, 422):
        raise HTTPException(status_code=400, detail="Bad year")
    if response.status_code == 503:
        raise HTTPException(status_code=503, detail="db not ready")
    logger.error(f"year_review: chats_service {response.status_code}: {response.text[:200]}")
    raise HTTPException(status_code=502, detail="Chats service error")
