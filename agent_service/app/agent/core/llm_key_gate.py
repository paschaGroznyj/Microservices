"""Проверка личного ключа моделей ДО запуска агента (main.handle_message).

Без личного ключа cloud.ru запрос не идёт в process_query (event_loop / not_loop):
в чат уходит заглушка, ни одного вызова модели. Общий CLOUD_LLM_ACCESS_KEY
остаётся только админам (веб-админ, админ по TG/MAX id, автотриггер админа).

Владелец ключа тот же, что в process_query (media_key_owner):
- веб и режим «Модель»: ключ default пользователя;
- личный TG/MAX-чат: ключ этого чата (tg_<id> / max_<id>) у владельца чата;
- автотриггер: ключ default автора триггера, если автор из веба.

Выключатель: REQUIRE_USER_LLM_KEY=0 — прежнее поведение (общий ключ для всех).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from .user_secrets import LLMKey, resolve_cloud_llm_key

log = logging.getLogger(__name__)

# Тексты заглушки — на согласовании.
NO_LLM_KEY_MSG_WEB = (
    "🔑 Чтобы агент отвечал, добавьте личный ключ Cloud.ru: "
    "Профиль → «Ключи API» → Cloud.ru. Запросы к моделям идут за счёт этого ключа."
)
NO_LLM_KEY_MSG_MESSENGER = (
    "🔑 Для этого чата не задан ключ Cloud.ru, поэтому агент не отвечает. "
    "Владелец чата может добавить его в веб-версии: Профиль → «Мессенджеры» → "
    "настройки чата → «Ключ Cloud.ru»."
)
NO_LLM_KEY_MSG_GROUP = (
    "🔑 Агент в этом чате не отвечает: для групповых чатов нужен ключ Cloud.ru, "
    "а он пока не задан."
)


def required() -> bool:
    return os.getenv("REQUIRE_USER_LLM_KEY", "1").strip().lower() not in ("0", "false", "no", "off")


@dataclass
class KeyGate:
    owner: dict = field(default_factory=dict)
    key: LLMKey | None = None
    blocked: bool = False
    reason: str = ""           # user | admin | shared_only | off | web | messenger | group
    message: str | None = None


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
    if is_messenger and is_group:
        return NO_LLM_KEY_MSG_GROUP
    return NO_LLM_KEY_MSG_MESSENGER if is_messenger else NO_LLM_KEY_MSG_WEB


async def check_llm_key(db, *, user_id, agent_model: str | None = None, models: dict | None = None,
                        is_telegram: bool = False, is_max: bool = False, initiated: bool = False,
                        trigger_owner: dict | None = None, tg_chat_id=None) -> KeyGate:
    """Можно ли владельцу запроса вызывать модели. В контекст агента ничего не пишет."""
    from ..event_loop import _resolve_messenger_owner, media_key_owner  # лениво: без цикла импортов

    is_messenger = is_telegram or is_max
    msg_owner = (await _resolve_messenger_owner(db, tg_chat_id, is_telegram)
                 if is_messenger and not initiated else None)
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
    return KeyGate(owner, None, True, reason,
                   blocked_message(is_messenger=is_messenger, is_group=is_group))
