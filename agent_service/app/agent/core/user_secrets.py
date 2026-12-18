"""Ключи внешних сервисов пользователя (vault.user_secrets) для инструментов агента.

Пишет auth_service (профиль), здесь только чтение основным пулом агента (DB_USER).
Роли SQL-инструмента (knowledge_manager, my_journal) к схеме vault доступа не имеют.

Формат шифротекста общий с auth_service/user_secrets.py: Fernet-токен от JSON
{"v": 1, "u": user_id, "p": provider, "n": name, "s": secret}; u/p/n сверяются.
Ключи шифрования: USER_SECRETS_KEYS (через запятую, ротация) или FERNET_KEY.

Значение ключа живёт только в памяти вызова инструмента: не логируется,
не возвращается модели и не кладётся в контекст запроса.
"""
import json
import logging
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from .config import ROUTER_API_KEY

log = logging.getLogger(__name__)

ROUTERAI = "routerai"
CLOUDRU = "cloudru"

CLOUD_KEY_ERROR_MSG = (
    "⚠️ Cloud.ru не принял ваш личный ключ API. Замените его в Профиль → «Ключи API» → Cloud.ru "
    "или удалите, тогда запросы пойдут через общий ключ."
)

NO_KEY_MSG = (
    "RouterAPI key is not set for this user. Tell the user to add their own "
    "RouterAPI key in Profile → «Ключи API» (generation is billed to that key), "
    "then retry."
)
NO_OWNER_MSG = (
    "RouterAPI generation here needs a personal key, but this chat has no "
    "linked web account to take it from. Ask the user to run it from the web chat."
)

_fernet: MultiFernet | None = None


def _f() -> MultiFernet | None:
    global _fernet
    if _fernet is None:
        raw = os.getenv("USER_SECRETS_KEYS") or os.getenv("FERNET_KEY") or ""
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        if not keys:
            return None
        _fernet = MultiFernet([Fernet(k) for k in keys])
    return _fernet


def decrypt(user_id: int, provider: str, name: str, token: str) -> str | None:
    f = _f()
    if f is None or not token:
        return None
    try:
        data = json.loads(f.decrypt(token.encode()))
    except (InvalidToken, ValueError):
        return None
    if data.get("u") != int(user_id) or data.get("p") != provider or data.get("n") != name:
        return None
    return data.get("s") or None


async def get_user_secret(pool, user_id: int, provider: str, name: str = "default") -> str | None:
    """Расшифрованный ключ юзера или None. Отмечает last_used_at."""
    if pool is None or not user_id:
        return None
    try:
        row = await pool.fetchrow(
            "UPDATE vault.user_secrets SET last_used_at = now() "
            "WHERE user_id = $1 AND provider = $2 AND name = $3 RETURNING secret_enc",
            int(user_id), provider, name)
    except Exception as e:  # схема ещё не применена, нет прав и т.п.
        log.warning("user_secret read failed provider=%s: %s", provider, type(e).__name__)
        return None
    if not row:
        return None
    secret = decrypt(int(user_id), provider, name, row["secret_enc"])
    if secret is None:
        log.warning("user_secret decrypt failed user_id=%s provider=%s", user_id, provider)
    return secret


async def resolve_router_api_key(agent) -> tuple[str | None, str | None]:
    """(api_key, error) для RouterAPI в текущем запросе.

    Владелец ключа кладётся в контекст запроса (media_key_owner) в process_query:
    web-юзер, автор группового сообщения или автор автотриггера с web-аккаунтом.

    Правила:
    - TG/MAX-чат (есть secret_name): берётся ТОЛЬКО ключ этого чата (tg_<id>/max_<id>).
      Откат на default web-ключа добавившего пользователя запрещён — чужой ключ
      не должен обслуживать чужой чат.
    - Web-запрос (нет secret_name): берётся ключ default владельца.
    - Общий ROUTER_API_KEY из env — только if is_admin, независимо от канала.
    """
    owner = agent._ctx_get("media_key_owner") if hasattr(agent, "_ctx_get") else None
    owner = owner if isinstance(owner, dict) else {}
    uid = owner.get("user_id")
    secret_name = owner.get("secret_name")  # None для web-запросов
    if uid:
        pool = getattr(getattr(agent, "db", None), "pool", None)
        if secret_name:
            # TG/MAX: только ключ конкретного чата, без откатов на web-default
            key = await get_user_secret(pool, uid, ROUTERAI, secret_name)
            if key:
                return key, None
            fb = owner.get("fallback_user_id")  # автотриггер в чате: web-автор триггера
            if fb:
                key = await get_user_secret(pool, fb, ROUTERAI, "default")
                if key:
                    return key, None
        else:
            # Web: ключ default владельца
            key = await get_user_secret(pool, uid, ROUTERAI, "default")
            if key:
                return key, None
    if owner.get("is_admin") and ROUTER_API_KEY:
        return ROUTER_API_KEY, None
    return None, (NO_KEY_MSG if uid else NO_OWNER_MSG)


class LLMKey:
    """Личный ключ LLM текущего запроса (лежит в request-local контексте агента).

    repr маскирует значение: контекст запроса может попасть в лог или трейс.
    """
    __slots__ = ("value", "provider")

    def __init__(self, value: str, provider: str = CLOUDRU):
        self.value = value
        self.provider = provider

    def __repr__(self) -> str:
        return f"LLMKey({self.provider}, ****{self.value[-4:] if len(self.value) >= 12 else ''})"

    __str__ = __repr__


async def resolve_cloud_llm_key(pool, owner: dict | None) -> LLMKey | None:
    """Личный ключ cloud.ru для моделей из models_config.yaml или None.

    Владелец тот же, что у RouterAPI (media_key_owner):
    - TG/MAX-чат (есть secret_name): только ключ этого чата, без отката на web-default;
    - автотриггер в TG/MAX-чате: ключ чата, затем default web-автора (fallback_user_id);
    - web, «Модель», автотриггер: ключ default владельца.
    None — работаем на общем CLOUD_LLM_ACCESS_KEY (для всех, не только для админа).
    """
    owner = owner if isinstance(owner, dict) else {}
    uid = owner.get("user_id")
    if not uid:
        return None
    key = await get_user_secret(pool, uid, CLOUDRU, owner.get("secret_name") or "default")
    if not key and owner.get("fallback_user_id"):
        # автотриггер в TG/MAX-чате без ключа чата: default web-автора триггера
        key = await get_user_secret(pool, owner["fallback_user_id"], CLOUDRU, "default")
    return LLMKey(key, CLOUDRU) if key else None


def is_llm_key_error(err) -> bool:
    """Ошибка ключа (повтор не поможет): 401/403 или «invalid api key» от шлюза cloud.ru."""
    if err is None:
        return False
    status = getattr(err, "status_code", None)
    if status is None:
        status = getattr(getattr(err, "response", None), "status_code", None)
    if status in (401, 403):
        return True
    text = str(err).lower()
    return any(m in text for m in (
        "invalid api key", "missing authorization", "authenticationerror", "permissiondeniederror",
        "error code: 401", "error code: 403",
    ))
