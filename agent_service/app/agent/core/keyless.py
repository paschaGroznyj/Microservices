"""Доступ без личного ключа Cloud.ru: одна «бесключевая» модель на общем ключе.

Временный режим, включается флагом compose KEYLESS_MODEL (тег или алиас модели из
models_config.yaml, например gigachat). Пусто — режим выключен, всё как раньше:
без личного ключа все модели идут на общем CLOUD_LLM_ACCESS_KEY.

Когда включён, у владельца запроса без личного ключа (и не админа):
- основная модель — только KEYLESS_MODEL; другая в запросе или в настройках
  чата (settings / telegram_chats / max_chats) не пропускается, в чат уходит
  просьба переключиться (main.handle_message, до process_query);
- любые другие обращения к моделям в этом запросе (лайт-цепочка: заголовки,
  саммари, журнал; субагенты, analyze_image, супервизор) уходят в ту же модель —
  RequestScopedModels / HarnessAgent._lite_chain;
- к системному промпту добавляется короткий контекст про личные ключи;
- UI получает список закрытых моделей из /internal/models?user_id=,
  /internal/providers_status?user_id= и /internal/models/access.

Тексты (системный контекст и ответы-просьбы) лежат вне Git:
agent_service/local-copy/keyless-model.ru.json (KEYLESS_TEXTS_FILE), формат:
{"system_prompt": "...", "web": "...", "messenger": "..."}; в тексты
подставляется {model} — подпись модели. Файл перечитывается при изменении mtime;
нет файла или поля — короткий текст из кода.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

CLOUDRU = "cloudru"

FALLBACK_SYSTEM_PROMPT = (
    "РЕЖИМ БЕЗ ЛИЧНОГО КЛЮЧА: у пользователя не добавлен личный API-ключ Cloud.ru, "
    "поэтому ему доступна только модель {model}. Остальные модели откроются после "
    "добавления ключа: Профиль → Ключи API → Cloud.ru (в Telegram/MAX: /start → Ключи API). "
    "Если пользователь спрашивает про другие модели, ключи или ограничения — коротко объясни "
    "это и помоги; в остальном работай как обычно и не навязывай тему ключей."
)
FALLBACK_WEB = (
    "Без личного API-ключа Cloud.ru доступна только модель **{model}**. "
    "Переключите модель на {model} в выборе модели или добавьте ключ: "
    "**Профиль → Ключи API → Cloud.ru**."
)
FALLBACK_MESSENGER = (
    "Без личного API-ключа Cloud.ru доступна только модель {model}. "
    "Переключите модель: /start → Модель → {model}, или добавьте ключ: /start → Ключи API → Cloud.ru."
)

_TEXT_LIMIT = 12000
_cache: dict = {"path": None, "mtime": None, "data": {}}


def _env_off(v: str | None) -> bool:
    return (v or "").strip().lower() in ("", "0", "false", "no", "off", "none")


def keyless_tag() -> str | None:
    """Тег бесключевой модели из KEYLESS_MODEL или None (режим выключен).

    Неизвестная модель — режим выключен (с предупреждением), чтобы опечатка
    во флаге не закрыла всем доступ.
    """
    raw = os.getenv("KEYLESS_MODEL", "")
    if _env_off(raw):
        return None
    from .agent_provider import _REGISTRY  # лениво: реестр грузит yaml
    cand = raw.strip().lower()
    if cand in _REGISTRY.models:
        return cand
    mapped = _REGISTRY.aliases.get(cand)
    if mapped in _REGISTRY.models:
        return mapped
    log.warning("KEYLESS_MODEL=%r: модели нет в models_config.yaml, режим выключен", raw)
    return None


def keyless_label(tag: str | None = None) -> str:
    tag = tag or keyless_tag()
    if not tag:
        return ""
    from .agent_provider import _REGISTRY
    spec = _REGISTRY.models.get(tag)
    return (spec.label if spec else "") or tag


def _texts_path() -> Path:
    default = Path(__file__).resolve().parents[3] / "local-copy/keyless-model.ru.json"
    return Path(os.getenv("KEYLESS_TEXTS_FILE", str(default)))


def _texts() -> dict:
    path = _texts_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _cache["path"] == str(path) and _cache["mtime"] == mtime:
        return _cache["data"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError) as e:
        log.warning("keyless texts %s: %s", path, type(e).__name__)
        data = {}
    _cache.update(path=str(path), mtime=mtime, data=data)
    return data


def _text(name: str, fallback: str, model_label: str) -> str:
    value = _texts().get(name)
    if not (isinstance(value, str) and value.strip() and len(value) <= _TEXT_LIMIT):
        value = fallback
    # {model} без str.format: в тексте могут быть другие фигурные скобки
    return value.strip().replace("{model}", model_label)


def system_prompt_block(tag: str | None = None) -> str:
    return _text("system_prompt", FALLBACK_SYSTEM_PROMPT, keyless_label(tag))


def blocked_message(*, is_messenger: bool, tag: str | None = None) -> str:
    if is_messenger:
        return _text("messenger", FALLBACK_MESSENGER, keyless_label(tag))
    return _text("web", FALLBACK_WEB, keyless_label(tag))


async def has_cloud_key(pool, owner: dict | None) -> bool:
    """Есть ли у владельца личный ключ Cloud.ru (без расшифровки и last_used_at)."""
    owner = owner if isinstance(owner, dict) else {}
    uid = owner.get("user_id")
    if pool is None or not uid:
        return False
    try:
        return bool(await pool.fetchval(
            "SELECT 1 FROM vault.user_secrets WHERE user_id = $1 AND provider = $2 AND name = $3",
            int(uid), CLOUDRU, owner.get("secret_name") or "default"))
    except Exception as e:  # нет схемы / прав — считаем, что ключа нет
        log.warning("keyless: key lookup failed: %s", type(e).__name__)
        return False


def all_model_tags() -> list[str]:
    from .agent_provider import _REGISTRY
    return list(_REGISTRY.models)


@dataclass
class ModelAccess:
    """Какие модели доступны владельцу запроса."""
    mode: str = "off"            # off | user | admin | keyless
    model: str | None = None     # бесключевая модель (только в mode=keyless)
    locked: list[str] = field(default_factory=list)

    @property
    def keyless(self) -> bool:
        return self.mode == "keyless"

    def allows(self, tag: str | None) -> bool:
        return not self.keyless or tag == self.model

    def to_dict(self) -> dict:
        label = keyless_label(self.model) if self.model else None
        return {"mode": self.mode, "keyless": self.keyless, "model": self.model,
                "label": label, "keyless_label": label,
                "locked": list(self.locked)}


def access_for(*, has_key: bool, is_admin: bool) -> ModelAccess:
    tag = keyless_tag()
    if tag is None:
        return ModelAccess("off")
    if has_key:
        return ModelAccess("user")
    if is_admin:
        return ModelAccess("admin")
    return ModelAccess("keyless", tag, [t for t in all_model_tags() if t != tag])


def owner_is_admin(owner: dict | None) -> bool:
    """Админ запроса: флаг из media_key_owner или web-владелец в ADMINS_BY_USER_ID."""
    owner = owner if isinstance(owner, dict) else {}
    if owner.get("is_admin"):
        return True
    try:
        from .config import ADMINS_BY_USER_ID
        return int(owner.get("user_id")) in ADMINS_BY_USER_ID
    except Exception:
        return False


def is_exempt_owner(owner: dict | None) -> bool:
    """Служебные входы (тик самоцикла user_id=-100 и т.п.) режимом не ограничиваем."""
    owner = owner if isinstance(owner, dict) else {}
    try:
        return int(owner.get("user_id")) < 0
    except (TypeError, ValueError):
        return False


def request_keyless_model(owner: dict | None, has_key: bool) -> str | None:
    """Тег бесключевой модели для запроса или None (ограничение не действует)."""
    tag = keyless_tag()
    if tag is None or has_key or owner_is_admin(owner) or is_exempt_owner(owner):
        return None
    return tag


async def access_for_owner(pool, owner: dict | None) -> ModelAccess:
    owner = owner if isinstance(owner, dict) else {}
    if keyless_tag() is None:
        return ModelAccess("off")
    if is_exempt_owner(owner):
        return ModelAccess("admin")
    has_key = await has_cloud_key(pool, owner)
    return access_for(has_key=has_key, is_admin=owner_is_admin(owner))


async def access_for_request(db, *, user_id=None, messenger: str | None = None,
                             chat_id=None) -> ModelAccess:
    """Доступ для UI: веб (user_id) или настройки TG/MAX чата (messenger + chat_id).

    Личный чат — владелец added_by_user_id и ключ этого чата/владельца; группа —
    владельца нет, значит, только бесключевая модель (как и при самом запросе).
    """
    if keyless_tag() is None:
        return ModelAccess("off")
    from ..event_loop import _resolve_messenger_owner, media_key_owner  # лениво: цикл импортов
    if messenger in ("tg", "max"):
        is_tg = messenger == "tg"
        owner_id = await _resolve_messenger_owner(db, chat_id, is_tg)
        owner = media_key_owner(None, is_telegram=is_tg, is_max=not is_tg, initiated=False,
                                trigger_owner=None, messenger_owner_id=owner_id,
                                messenger_chat_id=chat_id)
    else:
        owner = media_key_owner(user_id, is_telegram=False, is_max=False,
                                initiated=False, trigger_owner=None)
    return await access_for_owner(getattr(db, "pool", None), owner)


@dataclass
class ModelGate:
    access: ModelAccess
    owner: dict = field(default_factory=dict)
    blocked: bool = False
    message: str | None = None


async def check_model_access(db, *, user_id, agent_model: str | None, models: dict | None = None,
                             is_telegram: bool = False, is_max: bool = False,
                             initiated: bool = False, trigger_owner: dict | None = None,
                             tg_chat_id=None) -> ModelGate:
    """Проверка до process_query: пускаем ли запрос с моделью agent_model.

    Владелец тот же, что в process_query (media_key_owner). Модель — выбранная
    в запросе (web) или из настроек чата (TG/MAX, триггеры).
    """
    if keyless_tag() is None:
        return ModelGate(ModelAccess("off"))
    from ..event_loop import _resolve_messenger_owner, media_key_owner  # лениво: цикл импортов
    from .agent_provider import resolve_model_tag

    is_messenger = is_telegram or is_max
    msg_owner = (await _resolve_messenger_owner(db, tg_chat_id, is_telegram)
                 if is_messenger and not initiated else None)
    owner = media_key_owner(user_id, is_telegram=is_telegram, is_max=is_max,
                            initiated=initiated, trigger_owner=trigger_owner,
                            messenger_owner_id=msg_owner, messenger_chat_id=tg_chat_id)
    access = await access_for_owner(getattr(db, "pool", None), owner)
    if not access.keyless:
        return ModelGate(access, owner)
    try:
        tag = resolve_model_tag(agent_model, models)
    except Exception:
        tag = agent_model
    if access.allows(tag):
        return ModelGate(access, owner)
    return ModelGate(access, owner, True, blocked_message(is_messenger=is_messenger, tag=access.model))
