"""Страницы входа и регистрации, общие для api_gateway и api_gateway_sigma.

Шаблоны одни на оба gateway, поэтому и обработка форм одна. Вход и регистрация
— одна страница auth.html с двумя панелями; login.html / register.html только
выбирают открытую панель, auth.js переключает их без перезагрузки. Порядок как в обычных системах: регистрация не выдаёт сессию,
а ведёт на вход с подставленным логином.

Формы работают и без JS (обычный POST → HTML). auth.js шлёт те же формы
с заголовком X-Requested-With: fetch и получает JSON с полем для подсветки.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Awaitable, Callable, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

logger = logging.getLogger(__name__)

COOKIE_NAME = "users_access_token"
COOKIE_MAX_AGE_SECONDS = 14 * 24 * 60 * 60  # = ACCESS_TOKEN_EXPIRE_DAYS auth_service
AUTH_TIMEOUT = 15.0

# Логин: латиница, цифры, . _ -  (3..50, VARCHAR(50) в users).
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,50}$")

AUTH_DOWN = "Сервис авторизации не отвечает. Попробуйте через минуту"
REGISTERED = "Аккаунт создан, введите пароль"


def validate_register(username: str, password: str) -> Optional[tuple[str, str]]:
    """(поле, текст ошибки) или None. Кириллица ломает систему дальше по цепочке."""
    if not USERNAME_RE.match(username or ""):
        return ("username", "Логин: латинские буквы, цифры и символы . _ - (от 3 до 50)")
    if not password or not password.isascii():
        return ("password", "Пароль только латиницей: проверьте раскладку")
    if not (6 <= len(password) <= 72):
        return ("password", "Пароль должен быть от 6 до 72 символов")
    return None


def wants_json(request: Request) -> bool:
    return request.headers.get("x-requested-with", "").lower() == "fetch"


def set_session_cookie(resp: Response, token: str) -> None:
    resp.set_cookie(key=COOKIE_NAME, value=token, httponly=True,
                    max_age=COOKIE_MAX_AGE_SECONDS, samesite="lax", secure=False)


def _detail(resp: httpx.Response, fallback: str) -> tuple[str, Optional[str], Optional[str]]:
    """(текст, поле, код) из ответа auth_service; старый формат — только detail."""
    try:
        data = resp.json()
    except ValueError:
        return fallback, None, None
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, list):  # 422 от FastAPI
        return "Заполните логин и пароль", None, "validation"
    if not isinstance(detail, str) or not detail:
        detail = fallback
    return detail, data.get("field"), data.get("code")


def create_router(*, templates, auth_url: Callable[[], str],
                  is_authenticated: Callable[[Request], Awaitable[bool]]) -> APIRouter:
    router = APIRouter()

    def page(request: Request, name: str, *, status_code: int = 200, **ctx):
        base = {"request": request, "error": None, "message": None,
                "username": "", "field": None}
        base.update(ctx)
        return templates.TemplateResponse(name, base, status_code=status_code)

    def fail(request, name, status_code, error, field=None, code=None, username=""):
        if wants_json(request):
            return JSONResponse({"ok": False, "error": error, "field": field, "code": code},
                                status_code=status_code)
        return page(request, name, status_code=status_code, error=error,
                    field=field, username=username)

    def ok(request, url: str, token: Optional[str] = None):
        resp = (JSONResponse({"ok": True, "redirect": url}) if wants_json(request)
                else RedirectResponse(url=url, status_code=303))
        if token:
            set_session_cookie(resp, token)
        return resp

    async def post_auth(request: Request, path: str, **kw) -> httpx.Response:
        t0 = time.perf_counter()
        try:
            return await request.app.state.http_client.post(
                f"{auth_url()}{path}", timeout=AUTH_TIMEOUT, **kw)
        finally:
            logger.info("auth %s %.0f ms", path, (time.perf_counter() - t0) * 1000)

    @router.get("/login-page")
    async def login_page(request: Request, u: str = "", registered: int = 0):
        if await is_authenticated(request):
            return RedirectResponse(url="/", status_code=303)
        u = u if USERNAME_RE.match(u or "") else ""
        return page(request, "login.html", username=u,
                    message=REGISTERED if registered and u else None)

    @router.get("/register-page")
    async def register_page(request: Request, u: str = ""):
        if await is_authenticated(request):
            return RedirectResponse(url="/", status_code=303)
        return page(request, "register.html",
                    username=u if USERNAME_RE.match(u or "") else "")

    # Гостевой вход убран: старые ссылки ведут на регистрацию.
    @router.api_route("/without-register-page", methods=["GET", "POST"])
    async def without_register_page():
        return RedirectResponse(url="/register-page", status_code=303)

    @router.post("/login-web")
    async def login_web(request: Request, username: str = Form(""), password: str = Form("")):
        username = username.strip()
        if not username or not password:
            return fail(request, "login.html", 400, "Введите логин и пароль",
                        "username" if not username else "password", username=username)
        try:
            r = await post_auth(request, "/login",
                                data={"username": username, "password": password})
        except httpx.HTTPError as e:
            logger.warning("auth /login unreachable: %s", e)
            return fail(request, "login.html", 503, AUTH_DOWN, username=username)
        if r.status_code == 200:
            return ok(request, "/", r.json().get("access_token"))
        if r.status_code >= 500:
            return fail(request, "login.html", 503, AUTH_DOWN, username=username)
        error, field, code = _detail(r, "Неверный логин или пароль")
        return fail(request, "login.html", 401 if r.status_code == 401 else 400,
                    error, field, code, username=username)

    @router.post("/register-web")
    async def register_web(request: Request, username: str = Form(""), password: str = Form("")):
        username = username.strip()
        bad = validate_register(username, password)
        if bad:
            return fail(request, "register.html", 400, bad[1], bad[0], "validation",
                        username=username)
        try:
            r = await post_auth(request, "/register",
                                data={"username": username, "password": password})
        except httpx.HTTPError as e:
            logger.warning("auth /register unreachable: %s", e)
            return fail(request, "register.html", 503, AUTH_DOWN, username=username)
        if r.status_code == 200:
            return ok(request, "/login-page?" + urlencode({"u": username, "registered": 1}))
        if r.status_code >= 500:
            return fail(request, "register.html", 503, AUTH_DOWN, username=username)
        error, field, code = _detail(r, "Не удалось зарегистрироваться")
        return fail(request, "register.html", 409 if r.status_code == 409 else 400,
                    error, field, code, username=username)

    @router.get("/api/auth/username")
    async def username_status(request: Request, u: str = ""):
        """Живая подсказка в формах: свободен ли логин."""
        u = (u or "").strip()
        if not USERNAME_RE.match(u):
            return {"valid": False, "exists": False, "external": False}
        try:
            r = await post_auth(request, "/username/status", json={"username": u})
            data = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            data = None
        if not isinstance(data, dict):
            return JSONResponse({"valid": True, "error": "unavailable"}, status_code=503)
        return {"valid": True, "exists": bool(data.get("exists")),
                "external": bool(data.get("external"))}

    return router
