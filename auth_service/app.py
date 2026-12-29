import logging
import os
from pathlib import Path
from contextlib import asynccontextmanager
from jose import JWTError, jwt
from fastapi import FastAPI, Depends, HTTPException, Request, status, APIRouter
from fastapi.responses import JSONResponse, Response
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from users_tables import DataBaseUser
import user_secrets
import display_name as _display_name
from config import SECRET_KEY, ALGORITHM, REDIS_URL
import json
from datetime import datetime, timedelta, timezone
import httpx
from datetime import datetime, timezone

ACCESS_TOKEN_EXPIRE_DAYS = 14
COOKIE_MAX_AGE_SECONDS = 14 * 24 * 60 * 60
BASE_DIR = Path(__file__).parent


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

db = DataBaseUser()
service_auth_alive = False

# Redis-кэш персональных настроек (палитра и т.п.). Не критичный путь:
# если redis недоступен — просто ходим в Postgres, запрос не падает.
PREFS_TTL = 600  # секунд
try:
    import redis.asyncio as aioredis
    _redis = aioredis.from_url(REDIS_URL, decode_responses=True)
except Exception as e:
    logging.warning("auth: redis init failed: %s", e)
    _redis = None


def _prefs_key(user_id: int) -> str:
    return f"prefs:{user_id}"


async def _prefs_cache_get(user_id: int):
    if _redis is None:
        return None
    try:
        raw = await _redis.get(_prefs_key(user_id))
        return json.loads(raw) if raw else None
    except Exception as e:
        logging.debug("prefs cache get failed: %s", e)
        return None


async def _prefs_cache_set(user_id: int, data: dict):
    if _redis is None:
        return
    try:
        await _redis.set(_prefs_key(user_id), json.dumps(data), ex=PREFS_TTL)
    except Exception as e:
        logging.debug("prefs cache set failed: %s", e)
router = APIRouter(prefix='/auth', tags=['Auth'])

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="login")

# Ограничения длины логина/пароля.
# USERNAME_MAX=50 жёстко завязан на схему БД: users.username VARCHAR(50).
# Ввод длиннее упирался в Postgres (value too long) -> 500; теперь режем
# на уровне приложения и отдаём аккуратный 400.
# PASSWORD_MAX=72 — предел bcrypt: всё после 72 байт тихо игнорируется,
# поэтому длиннее принимать нельзя (иначе часть пароля не проверяется).
USERNAME_MIN = 3
USERNAME_MAX = 50
PASSWORD_MIN = 6
PASSWORD_MAX = 72


class CredError(HTTPException):
    """HTTPException с машинным кодом и полем формы — gateway подсвечивает поле."""

    def __init__(self, status_code: int, detail: str, *, code: str, field: str | None = None):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code
        self.field = field


def _fail(status_code: int, detail: str, code: str, field: str | None = None) -> JSONResponse:
    # detail остаётся строкой: старые клиенты читают только его
    return JSONResponse({"detail": detail, "code": code, "field": field}, status_code=status_code)


def validate_credentials(username: str, password: str, *, check_password: bool = True):
    """Проверка длины логина/пароля. Кидает HTTPException 400 при нарушении.

    check_password=False — для логина (не навязываем правила длины старым
    паролям, проверяем только логин, чтобы длинный username не ронял БД).
    """
    uname = (username or "").strip()
    if not (USERNAME_MIN <= len(uname) <= USERNAME_MAX):
        raise CredError(
            400, f"Логин должен быть от {USERNAME_MIN} до {USERNAME_MAX} символов",
            code="username_length", field="username",
        )
    if check_password:
        # bcrypt считает в байтах — проверяем длину в байтах UTF-8.
        pwd_bytes = len((password or "").encode("utf-8"))
        if pwd_bytes < PASSWORD_MIN:
            raise CredError(
                400, f"Пароль должен быть не короче {PASSWORD_MIN} символов",
                code="password_short", field="password",
            )
        if pwd_bytes > PASSWORD_MAX:
            raise CredError(
                400, f"Пароль должен быть не длиннее {PASSWORD_MAX} символов",
                code="password_long", field="password",
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    global service_auth_alive
    # Startup
    service_auth_alive = True
    await db.init_db_pool()
    yield
    # Shutdown
    service_auth_alive = False
    await db.pool.close()

app = FastAPI(title="Auth Service", lifespan=lifespan)


@app.exception_handler(CredError)
async def _cred_error_handler(request: Request, exc: CredError):
    return _fail(exc.status_code, exc.detail, exc.code, exc.field)


USER_EXISTS = "Логин уже зарегистрирован. Если это ваш аккаунт, войдите"
# @app.on_event("startup")
# async def startup():
#     await db.init_db_pool()
#
# @app.on_event("shutdown")
# async def shutdown():
#     await db.pool.close()
# app.mount("/static", StaticFiles(directory="static"), name="static")
# templates = Jinja2Templates(directory=BASE_DIR / "templates")

def get_auth_data():
    return {"secret_key": SECRET_KEY, "algorithm": ALGORITHM}

def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire})
    auth_data = get_auth_data()
    encode_jwt = jwt.encode(to_encode, auth_data['secret_key'], algorithm=auth_data['algorithm'])
    return encode_jwt


def get_token(request: Request):
    token = request.cookies.get('users_access_token')
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Token not found')
    return token



@app.post("/register")
async def register(form_data: OAuth2PasswordRequestForm = Depends()):
    validate_credentials(form_data.username, form_data.password)
    user_id = await db.add_user(form_data.username, form_data.password)
    if user_id:
        return {"msg": f"Пользователь {form_data.username} зарегистрирован", "user_id": user_id}
    return _fail(409, USER_EXISTS, "user_exists", "username")


@app.post("/login")
async def login(response: Response, form_data: OAuth2PasswordRequestForm = Depends()):
    # На логине проверяем только длину логина (чтобы >50 символов не упёрлись
    # в VARCHAR(50) и не дали 500). Правила длины пароля на логин не навязываем.
    validate_credentials(form_data.username, form_data.password, check_password=False)
    # Сначала смотрим, что за аккаунт: форме нужна точная причина отказа
    kind = await db.get_login_kind(form_data.username)
    if kind is None:
        return _fail(401, "Такого логина нет. Проверьте написание или зарегистрируйтесь",
                     "user_not_found", "username")
    if kind == "external":
        return _fail(401, "У аккаунта пока нет пароля. Войдите через Authentik (uva-advanced.ru) и задайте пароль в профиле",
                     "external_account", "username")
    user_id = await db.check_user_password(form_data.username, form_data.password, back_user_id=True)
    if not user_id:
        return _fail(401, "Неверный пароль", "wrong_password", "password")
    access_token = create_access_token({
        "sub": form_data.username,
        "user_id": user_id["id"]
    })
    response.set_cookie(
        key="users_access_token",
        value=access_token,
        httponly=True,
        max_age=COOKIE_MAX_AGE_SECONDS
    )
    return {"access_token": access_token, "token_type": "bearer"}


@app.post("/authentik")
async def authentik_login(request: Request):
    """Вход через никнейм authentik"""
    data = await request.json()
    # Внешняя аутентификация: пароля нет, пишем dummy-хеш.
    # Идемпотентно — при повторном входе вернётся id существующего юзера.
    user_id = await db.add_user(data["username"], external=True, source="authentik")
    return {"user_id": user_id}
    

@app.post("/register-and-login")
async def register_and_login(response: Response, form_data: OAuth2PasswordRequestForm = Depends()):
    """Регистрация + автоматический логин (оптимизированный обработчик)"""
    validate_credentials(form_data.username, form_data.password)
    user_id = await db.add_user(form_data.username, form_data.password)
    if not user_id:
        return _fail(409, USER_EXISTS, "user_exists", "username")

    access_token = create_access_token({
        "sub": form_data.username,
        "user_id": user_id
    })
    response.set_cookie(
        key="users_access_token",
        value=access_token,
        httponly=True,
        max_age=COOKIE_MAX_AGE_SECONDS
    )
    return {"access_token": access_token, "token_type": "bearer", "user_id": user_id}

@app.post("/username/status")
async def username_status(request: Request):
    """Живая проверка логина в формах: занят ли, есть ли у аккаунта пароль."""
    data = await request.json()
    username = str((data or {}).get("username") or "").strip()
    if not (USERNAME_MIN <= len(username) <= USERNAME_MAX):
        return {"exists": False, "external": False}
    kind = await db.get_login_kind(username)
    return {"exists": kind is not None, "external": kind == "external"}


@app.post("/logout")
async def logout_user(response: Response):
    response.delete_cookie(key="users_access_token")
    return {'message': 'Пользователь успешно вышел из системы'}

@app.post("/profile/me")
async def me(request: Request):
    data = await request.json()
    username = data['username']
    logging.info(f"profile_me: {username}")
    result = await db.get_user_stats(username=username)
    return result


# ── Смена пароля из профиля. Вызывает только gateway, user_id — из его сессии.
# Неверный текущий пароль считаем в Redis: украденная cookie не должна давать
# перебор пароля (иначе вор получит постоянный доступ вместо 14-дневного).
PWD_FAIL_LIMIT = 5
PWD_FAIL_WINDOW = 15 * 60  # секунд


def _pwd_fail_key(user_id: int) -> str:
    return f"pwdchg:fail:{user_id}"


async def _pwd_fails(user_id: int) -> int:
    if _redis is None:
        return 0
    try:
        return int(await _redis.get(_pwd_fail_key(user_id)) or 0)
    except Exception as e:
        logging.debug("pwd fail get failed: %s", e)
        return 0


async def _pwd_fail_hit(user_id: int) -> int:
    if _redis is None:
        return 0
    try:
        key = _pwd_fail_key(user_id)
        n = int(await _redis.incr(key))
        if n == 1:
            await _redis.expire(key, PWD_FAIL_WINDOW)
        return n
    except Exception as e:
        logging.debug("pwd fail incr failed: %s", e)
        return 0


async def _pwd_fail_reset(user_id: int) -> None:
    if _redis is None:
        return
    try:
        await _redis.delete(_pwd_fail_key(user_id))
    except Exception as e:
        logging.debug("pwd fail reset failed: %s", e)


def _pwd_user_id(data) -> int:
    user_id = data.get("user_id") if isinstance(data, dict) else None
    if type(user_id) is not int or user_id <= 0:
        raise HTTPException(status_code=400, detail="positive integer user_id required")
    return user_id


def _pwd_sso(data) -> bool:
    """gateway шлёт sso=true, только если запрос пришёл с заголовками Authentik."""
    return isinstance(data, dict) and data.get("sso") is True


@app.post("/profile/password/status")
async def password_status(request: Request):
    """Есть ли пароль и нужен ли текущий для смены.

    has_password=False — Authentik-аккаунт с dummy-хешем, пароль можно только задать.
    need_current=False — вход подтвердил Authentik, текущий пароль не спрашиваем.
    can_change=False — Authentik-аккаунт без заголовков Authentik: раздел скрыт.
    """
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    found = await db.get_password_kind_by_id(_pwd_user_id(data))
    if found is None:
        return _fail(404, "Пользователь не найден", "user_not_found")
    has_password = found[1] == "password"
    sso = _pwd_sso(data)
    return {"username": found[0], "has_password": has_password,
            "need_current": not sso, "can_change": has_password or sso}


@app.post("/profile/password/change")
async def password_change(request: Request):
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    user_id = _pwd_user_id(data)
    sso = _pwd_sso(data)
    current = None if sso else data.get("current_password")
    new = data.get("new_password")
    if not sso and (not isinstance(current, str) or not current):
        return _fail(400, "Введите текущий пароль", "current_required", "current_password")
    if not isinstance(new, str) or not new:
        return _fail(400, "Введите новый пароль", "new_required", "new_password")
    if not new.isascii():
        return _fail(400, "Пароль только латиницей: проверьте раскладку", "password_layout", "new_password")
    n_bytes = len(new.encode("utf-8"))
    if n_bytes < PASSWORD_MIN or n_bytes > PASSWORD_MAX:
        return _fail(400, f"Пароль должен быть от {PASSWORD_MIN} до {PASSWORD_MAX} символов",
                     "password_length", "new_password")
    if new == current:
        return _fail(400, "Новый пароль совпадает с текущим", "same_password", "new_password")
    # Счётчик неверных попыток нужен только там, где проверяем текущий пароль
    if not sso and await _pwd_fails(user_id) >= PWD_FAIL_LIMIT:
        return _fail(429, "Слишком много неверных попыток. Попробуйте через 15 минут",
                     "too_many_attempts", "current_password")

    result = await db.change_password(user_id, current, new)
    if result == "wrong_password":
        left = PWD_FAIL_LIMIT - await _pwd_fail_hit(user_id)
        logging.info(f"password_change: user_id={user_id} wrong current password")
        text = "Текущий пароль неверный"
        if 0 < left < PWD_FAIL_LIMIT - 1:
            text += f". Осталось попыток: {left}"
        return _fail(401, text, "wrong_password", "current_password")
    if result == "same_password":
        return _fail(400, "Новый пароль совпадает с текущим", "same_password", "new_password")
    if result == "external":
        return _fail(409, "У аккаунта нет пароля. Задайте его в профиле, открыв AuGent через корпоративный вход",
                     "external_account")
    if result == "not_found":
        return _fail(404, "Пользователь не найден", "user_not_found")
    if result == "changed_meanwhile":
        return _fail(409, "Пароль только что изменили в другой вкладке. Обновите страницу",
                     "changed_meanwhile")
    await _pwd_fail_reset(user_id)
    logging.info(f"password_change: user_id={user_id} ok sso={sso}")
    return {"ok": True}

# ── Ключи внешних сервисов (vault.user_secrets). Вызывает только gateway,
# user_id берётся из проверенной сессии там. Значение ключа назад не отдаём.
def _secret_args(data: dict) -> tuple[int, str, str]:
    try:
        user_id = int(data["user_id"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="user_id required")
    provider = str(data.get("provider") or "").strip().lower()
    name = str(data.get("name") or "default").strip().lower()
    return user_id, provider, name


@app.post("/profile/secrets/list")
async def secrets_list(request: Request):
    user_id, _, _ = _secret_args(await request.json())
    return {"items": await db.list_user_secrets(user_id),
            "providers": [{"id": k, "label": v["label"]} for k, v in user_secrets.PROVIDERS.items()]}


@app.post("/profile/secrets/set")
async def secrets_set(request: Request):
    data = await request.json()
    user_id, provider, name = _secret_args(data)
    try:
        secret = user_secrets.validate(provider, str(data.get("secret") or ""), name)
    except user_secrets.SecretError as e:
        raise HTTPException(status_code=400, detail=str(e))
    checked = await user_secrets.check_remote(provider, secret)
    if checked is False:
        label = user_secrets.PROVIDERS[provider]["label"]
        logging.info(f"user_secret rejected by provider: user_id={user_id} provider={provider}")
        raise HTTPException(status_code=400, detail=f"{label} не принял ключ. Проверьте, что он скопирован целиком")
    try:
        item = await db.set_user_secret(user_id, provider, secret, name)
    except user_secrets.SecretError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logging.info(f"user_secret set: user_id={user_id} provider={provider} name={name} checked={checked}")
    return {**item, "checked": checked}


@app.post("/profile/secrets/delete")
async def secrets_delete(request: Request):
    user_id, provider, name = _secret_args(await request.json())
    deleted = await db.delete_user_secret(user_id, provider, name)
    logging.info(f"user_secret delete: user_id={user_id} provider={provider} name={name} -> {deleted}")
    return {"deleted": deleted}


@app.post("/profile/privileges/check")
async def privileges_check(request: Request):
    """Внутренний read-only маршрут: gateway передаёт user_id из своей сессии.

    Нет публичного прокси и нет маршрута назначения привилегий.
    """
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    user_id = data.get("user_id") if isinstance(data, dict) else None
    if type(user_id) is not int or user_id <= 0:
        raise HTTPException(status_code=400, detail="positive integer user_id required")
    return {"privileged": await db.is_privileged_user(user_id)}


@app.post("/profile/display-name/get")
async def display_name_get(request: Request):
    """Внутренний маршрут: user_id даёт gateway из своей сессии."""
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    user_id = _pwd_user_id(data)
    return {"display_name": await db.get_display_name(user_id)}


@app.post("/profile/display-name/set")
async def display_name_set(request: Request):
    """Ставит ник (users.display_name); пустая строка или null сбрасывает его."""
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    user_id = _pwd_user_id(data)
    try:
        return await db.set_display_name(user_id, data.get("display_name"))
    except _display_name.DisplayNameError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except LookupError as e:
        if str(e) == "taken":
            raise HTTPException(status_code=409, detail="Этот ник уже занят")
        raise HTTPException(status_code=404, detail="Пользователь не найден")


@app.post("/profile/preferences/get")
async def preferences_get(request: Request):
    """Персональные настройки юзера по user_id. Redis-cache → Postgres."""
    data = await request.json()
    user_id = data["user_id"]
    cached = await _prefs_cache_get(user_id)
    if cached is not None:
        return cached
    result = await db.get_user_preferences(user_id=user_id)
    await _prefs_cache_set(user_id, result)
    return result


@app.post("/profile/preferences/set")
async def preferences_set(request: Request):
    """UPSERT палитры/extra по user_id + инвалидация кэша."""
    data = await request.json()
    user_id = data["user_id"]
    palette = data.get("palette")  # None => не трогаем
    extra = data.get("extra")
    result = await db.upsert_user_preferences(
        user_id=user_id, palette=palette, extra=extra
    )
    await _prefs_cache_set(user_id, result)
    return result



@app.post("/whatsnew/pending")
async def whatsnew_pending(request: Request):
    """
    Что показать юзеру при входе: онбординг-демо (для новых) и непросмотренные
    published-обновления. Аутентификацию делает gateway (get_current_user по
    куке), сюда прилетает уже готовый user_id в теле — как в /profile/me.
    """
    data = await request.json()
    user_id = data.get("user_id")
    # if user_id == 56:
    #     return {"demo": True, "updates": []}
    if user_id is None:
        raise HTTPException(status_code=400, detail="user_id обязателен")
    lazy = bool(data.get("lazy"))
    result = await db.get_pending_whatsnew(user_id=int(user_id), lazy=lazy)
    return result


@app.post("/whatsnew/history")
async def whatsnew_history(request: Request):
    """Все опубликованные обновления с фичами — кнопка «Обновления» в профиле."""
    data = await request.json()
    user_id = data.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=400, detail="user_id обязателен")
    # Черновики релизов видят только id из WHATSNEW_PREVIEW_USERS (через запятую).
    preview = {x.strip() for x in os.getenv("WHATSNEW_PREVIEW_USERS", "").split(",") if x.strip()}
    drafts = str(user_id) in preview
    return {"updates": await db.get_whatsnew_history(include_drafts=drafts)}


@app.post("/whatsnew/updates/body")
async def whatsnew_update_body(request: Request):
    """Текст одного обновления для ленивой догрузки (только published)."""
    data = await request.json()
    update_id = data.get("update_id")
    if data.get("user_id") is None or update_id is None:
        raise HTTPException(status_code=400, detail="user_id и update_id обязательны")
    try:
        update_id = int(update_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="update_id должен быть числом")
    row = await db.get_app_update_body(update_id)
    if not row:
        raise HTTPException(status_code=404, detail="Обновление не найдено")
    return row


@app.post("/whatsnew/demo/seen")
async def whatsnew_demo_seen(request: Request):
    """Юзер закрыл онбординг-демо — больше не показываем."""
    data = await request.json()
    user_id = data.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=400, detail="user_id обязателен")
    await db.mark_demo_seen(user_id=int(user_id))
    return {"status": "ok"}


@app.post("/whatsnew/updates/seen")
async def whatsnew_update_seen(request: Request):
    """Юзер закрыл обновление(я) — помечаем как просмотренные в user_seen_updates."""
    data = await request.json()
    user_id = data.get("user_id")
    update_id = data.get("update_id")
    update_ids = data.get("update_ids")
    ids = []
    if isinstance(update_ids, list):
        ids.extend(int(x) for x in update_ids if x is not None)
    if update_id is not None:
        ids.append(int(update_id))
    if user_id is None or not ids:
        raise HTTPException(status_code=400, detail="user_id и update_id/update_ids обязательны")
    await db.mark_updates_seen(user_id=int(user_id), update_ids=ids)
    return {"status": "ok", "seen_count": len(set(ids))}


@app.get("/health")
async def health():
    status = "ok" if service_auth_alive else "error"
    return {"service": "auth_service", "status": status}

# import uvicorn
# from utils.config import PORT_AUTH_SERVICE
#
# if __name__ == "__main__":
#     uvicorn.run(app, host="127.0.0.1", port=int(PORT_AUTH_SERVICE), reload=True)

# uvicorn auth_service.app:app --host 127.0.0.1 --port 8000 --reload
