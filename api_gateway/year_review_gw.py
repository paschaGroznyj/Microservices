"""year_review_gw.py — итоги года пользователя в гейтвее.

  GET /api/year-review?year=2026
  GET /api/year-review/status

Прокси в chats_service GET /year-review: user_id гейтвей подставляет сам из
сессии (страница итогов открывается только про себя), наружу id не принимаем.
Ответ модуля chats_service отдаётся как есть — контракт описан в
chats_service/app/year_review.py.

Доступ по времени: YEAR_REVIEW_OPEN_AT — момент, с которого итоги открыты всем
(ISO, например 2026-12-31T00:00+03:00; без пояса — по Москве). До него и при
пустом/битом значении итоги видят только админы (ADMIN_USERNAMES), остальным
/api/year-review отвечает 403. Фронт спрашивает /status и без него кнопку не
рисует:
  {"available": bool,   можно открыть итоги
   "preview":   bool,   админ смотрит до запуска
   "open_at":   str | None,
   "opens_in":  int | None}   секунд до запуска, если он ещё впереди

Модуль одинаково кладётся в api_gateway и api_gateway_sigma: у гейтвеев разные
контексты сборки, транспорт передаётся через bind().
  http_client      httpx.AsyncClient
  chats_url        базовый url chats_service
  get_current_user(request) -> dict | None
  admin_usernames  логины админов
"""
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)
router = APIRouter()

OPEN_AT_ENV = "YEAR_REVIEW_OPEN_AT"
NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}

_http = None
_chats_url = ""
_get_current_user = None
_admins: frozenset = frozenset()


def bind(http_client, chats_url: str, get_current_user, admin_usernames=()) -> None:
    global _http, _chats_url, _get_current_user, _admins
    _http, _chats_url, _get_current_user = http_client, chats_url.rstrip("/"), get_current_user
    _admins = frozenset(admin_usernames or ())


def _msk():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Moscow")
    except Exception:
        return timezone(timedelta(hours=3))


@lru_cache(maxsize=8)
def _parse_open_at(raw: str) -> datetime | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw)
    except ValueError:
        logger.warning(f"year_review: {OPEN_AT_ENV}={raw!r} не разобран, итоги открыты только админам")
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=_msk())


def open_at() -> datetime | None:
    """Момент запуска для всех. None — не задан или не разобран."""
    return _parse_open_at(os.getenv(OPEN_AT_ENV) or "")


def access(user: dict | None, now: datetime | None = None) -> dict:
    admin = bool(user) and user.get("username") in _admins
    at = open_at()
    now = now or datetime.now(timezone.utc)
    launched = at is not None and now >= at
    return {
        "available": launched or admin,
        "preview": admin and not launched,
        "open_at": at.isoformat() if at else None,
        "opens_in": int((at - now).total_seconds()) if at and not launched else None,
    }


async def _user(request: Request) -> dict:
    if _http is None or _get_current_user is None:
        raise HTTPException(status_code=503, detail="year review not ready")
    user = await _get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


@router.get("/api/year-review/status")
async def year_review_status(request: Request):
    """Открыты ли итоги текущему пользователю. Без БД: время + роль."""
    return JSONResponse(content=access(await _user(request)), headers=NO_STORE)


@router.get("/api/year-review")
async def year_review(request: Request, year: int | None = Query(None, ge=2020, le=2100)):
    """Итоги года для текущего пользователя. Ответ — как у chats_service."""
    user = await _user(request)
    if not access(user)["available"]:
        raise HTTPException(status_code=403, detail="Итоги года ещё не открыты")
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
