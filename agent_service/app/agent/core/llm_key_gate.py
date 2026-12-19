"""Проверка личного ключа моделей ДО запуска агента (main.handle_message).

Без личного ключа cloud.ru запрос не идёт в process_query (event_loop / not_loop):
в чат уходит заглушка, ни одного вызова модели. Общий CLOUD_LLM_ACCESS_KEY
остаётся только админам (веб-админ, админ по TG/MAX id, автотриггер админа).

Владелец ключа тот же, что в process_query (media_key_owner):
- веб и режим «Модель»: ключ default пользователя;
- личный TG/MAX-чат: ключ этого чата (tg_<id> / max_<id>) у владельца чата;
- автотриггер в TG/MAX-чате: ключ этого чата (кто бы ни создал триггер),
  иначе ключ default автора триггера, если автор из веба;
- прочий автотриггер: ключ default автора триггера, если автор из веба.

Новичкам доступны N веб-запросов на общем ключе из env (по умолчанию 3).
Право выдаётся при миграции пользователям с ожидающим онбордингом, новым
аккаунтам — автоматически. Завершение тура и удаление чатов квоту не меняют.
Атомарный счётчик в users не позволяет параллельным запросам превысить N.
TG/MAX, автотриггеры и тики самоцикла эту квоту не используют.

Выключатели: REQUIRE_USER_LLM_KEY=0 — прежнее поведение (общий ключ для всех);
ONBOARDING_SHARED_LLM_KEY=0 — отключить исключение для новичков.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
import os
from dataclasses import dataclass, field

from .user_secrets import LLMKey, resolve_cloud_llm_key

log = logging.getLogger(__name__)

# Safe fallback when the external deployment copy is not installed.
NO_LLM_KEY_MSG_WEB = "Для продолжения работы добавьте ключ Cloud.ru: [Ключи API](/#profile-cloudru)."
NO_LLM_KEY_MSG_MESSENGER = "Для продолжения работы добавьте ключ Cloud.ru: /start → Ключи API → Cloud.ru."
NO_LLM_KEY_MSG_GROUP = NO_LLM_KEY_MSG_MESSENGER


def _configured_message(channel: str, fallback: str) -> str:
    default = Path(__file__).resolve().parents[3] / "local-copy/llm-key-messages.ru.json"
    path = os.getenv("LLM_KEY_MESSAGES_FILE", str(default))
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        value = data.get(channel) if isinstance(data, dict) else None
        if isinstance(value, str) and value.strip() and len(value) <= 12000:
            return value.strip()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return fallback


def required() -> bool:
    return os.getenv("REQUIRE_USER_LLM_KEY", "1").strip().lower() not in ("0", "false", "no", "off")


def onboarding_shared_allowed() -> bool:
    """Включена ли пробная квота веб-пользователей на общем ключе."""
    return os.getenv("ONBOARDING_SHARED_LLM_KEY", "1").strip().lower() not in ("0", "false", "no", "off")


def onboarding_request_limit() -> int:
    """Количество пробных запросов на аккаунт; 0 отключает квоту."""
    try:
        return max(0, int(os.getenv("ONBOARDING_SHARED_LLM_REQUESTS", "3")))
    except ValueError:
        log.warning("Invalid ONBOARDING_SHARED_LLM_REQUESTS; using 3")
        return 3


CLAIM_ONBOARDING_REQUEST_SQL = """
    UPDATE public.users
    SET onboarding_llm_requests_used = onboarding_llm_requests_used + 1
    WHERE id = $1 AND onboarding_llm_eligible
      AND onboarding_llm_requests_used < $2
    RETURNING onboarding_llm_requests_used
"""


async def claim_onboarding_request(pool, uid) -> bool:
    """Атомарно списать один пробный запрос. Ошибка БД/нет миграции — отказ.

    Считаем допущенные пользовательские запросы, а не отдельные LLM-вызовы.
    Списание до process_query; ошибка модели не возвращает квоту автоматически.
    """
    limit = onboarding_request_limit()
    if pool is None or not onboarding_shared_allowed() or not limit:
        return False
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return False
    if uid <= 0:
        return False
    try:
        used = await pool.fetchval(CLAIM_ONBOARDING_REQUEST_SQL, uid, limit)
    except Exception as e:
        log.warning("llm_key_gate: trial claim failed: %s", type(e).__name__)
        return False
    return used is not None


@dataclass
class KeyGate:
    owner: dict = field(default_factory=dict)
    key: LLMKey | None = None
    blocked: bool = False
    reason: str = ""           # user | admin | shared_only | onboarding | off | web | messenger | group
    message: str | None = None
    is_new_user: bool = False  # списан один запрос пробной квоты на общем ключе


def _model_needs_user_key(agent_model: str | None, models: dict | None) -> bool:
    """Модель принимает личный ключ (user_key_provider непустой)? Иначе требовать нечего."""
    try:
        from .agent_provider import _spec_for_tag, resolve_model_tag
        tag = resolve_model_tag(agent_model, models)
        spec = _spec_for_tag(tag) if tag else None
    except Exception as e:  # подменённый реестр в тестах и т.п.
        log.debug("llm_key_gate: spec lookup failed: %s", type(e).__name__)
        return True
    return spec is None or bool(spec.user_key_provider)


def blocked_message(*, is_messenger: bool, is_group: bool) -> str:
    channel = "messenger" if is_messenger else "web"
    fallback = NO_LLM_KEY_MSG_MESSENGER if is_messenger else NO_LLM_KEY_MSG_WEB
    return _configured_message(channel, fallback)


async def check_llm_key(db, *, user_id, agent_model: str | None = None, models: dict | None = None,
                        is_telegram: bool = False, is_max: bool = False, initiated: bool = False,
                        trigger_owner: dict | None = None, tg_chat_id=None,
                        allow_onboarding_trial: bool = True) -> KeyGate:
    """Можно ли владельцу запроса вызывать модели. В контекст агента ничего не пишет."""
    from ..event_loop import _resolve_messenger_owner, media_key_owner  # лениво: без цикла импортов

    is_messenger = is_telegram or is_max
    msg_owner = (await _resolve_messenger_owner(db, tg_chat_id, is_telegram)
                 if is_messenger else None)
    owner = media_key_owner(user_id, is_telegram=is_telegram, is_max=is_max,
                            initiated=initiated, trigger_owner=trigger_owner,
                            messenger_owner_id=msg_owner, messenger_chat_id=tg_chat_id)
    try:
        key = await resolve_cloud_llm_key(getattr(db, "pool", None), owner)
    except Exception as e:
        log.warning("llm_key_gate: key read failed: %s", type(e).__name__)
        key = None
    if key is not None:
        return KeyGate(owner, key, False, "user")
    if owner.get("is_admin"):
        return KeyGate(owner, None, False, "admin")
    if not _model_needs_user_key(agent_model, models):
        return KeyGate(owner, None, False, "shared_only")
    if not required():
        return KeyGate(owner, None, False, "off")
    is_group = is_messenger and str(tg_chat_id or "").startswith("-")
    reason = ("group" if is_group else "messenger") if is_messenger else "web"
    if (reason == "web" and not initiated and allow_onboarding_trial
            and await claim_onboarding_request(getattr(db, "pool", None), owner.get("user_id"))):
        # Квота списана атомарно; прохождение тура не влияет на доступ.
        return KeyGate(owner, None, False, "onboarding", None, is_new_user=True)
    return KeyGate(owner, None, True, reason,
                   blocked_message(is_messenger=is_messenger, is_group=is_group))
