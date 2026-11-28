"""onboarding_gw.py — интерактивный тур для новых пользователей.

  GET /api/onboarding/tour.js   модуль тура (window.OnboardingTour)
  GET /api/onboarding/tour.css  его стили

Файлы лежат вне /static (api_gateway/onboarding/) и отдаются только
авторизованному юзеру, у которого онбординг ещё не пройден: флаг demo из
auth_service /whatsnew/pending (тот же, по которому whatsnew.js решает,
грузить ли тур). Остальным 404, так что у старых пользователей тур не
лежит ни в кэше браузера, ни в бандле страницы.
MOCK: auth для user_id=56 всегда отдаёт demo=true (users_tables.get_pending_whatsnew).
"""
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

logger = logging.getLogger(__name__)

router = APIRouter()

_DIR = Path(__file__).resolve().parent / "onboarding"
_FILES = {
    "tour.js": "application/javascript",
    "tour.css": "text/css",
}

_http = None
_auth_url = ""
_get_current_user = None


def bind(http_client, auth_url, get_current_user):
    global _http, _auth_url, _get_current_user
    _http = http_client
    _auth_url = auth_url
    _get_current_user = get_current_user


async def _demo_pending(user_id) -> bool:
    try:
        r = await _http.post(f"{_auth_url}/whatsnew/pending",
                             json={"user_id": user_id, "lazy": True}, timeout=5.0)
    except Exception as e:
        logger.warning("onboarding_gw: pending failed: %s", e)
        raise HTTPException(status_code=502, detail="auth_service unavailable")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="auth_service error")
    return bool((r.json() or {}).get("demo"))


@router.get("/api/onboarding/{name}", include_in_schema=False)
async def onboarding_asset(name: str, request: Request):
    media = _FILES.get(name)
    if media is None:
        raise HTTPException(status_code=404)
    user = await _get_current_user(request) if _get_current_user else None
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not await _demo_pending(user["user_id"]):
        raise HTTPException(status_code=404)
    return FileResponse(_DIR / name, media_type=media,
                        headers={"Cache-Control": "private, no-cache"})
