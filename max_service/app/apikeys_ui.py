"""Раздел «Ключи API» в /start MAX-бота.

Два ключа личного чата:
- Cloud.ru: модели агента. Без него агент в этом чате не отвечает (кроме админа),
  см. agent_service core/llm_key_gate.py. Тот же ключ задаётся в вебе:
  Профиль → Мессенджеры → настройки чата → «Ключ Cloud.ru».
- RouterAPI: категория «Видео и аудио».

Маршрут сохранения тот же, что у профиля AuGent: ключ пишет auth_service в
vault.user_secrets под web user_id. Бот обращается к chats_service
(/max/secrets*), тот берёт владельца личного чата (max_chats.added_by_user_id)
и вызывает auth_service /profile/secrets/* (там же проверка ключа Cloud.ru).
Значение ключа назад не приходит.
"""
from __future__ import annotations

import logging
import re

import httpx

log = logging.getLogger(__name__)

PROVIDER = "routerai"   # провайдер по умолчанию для старых callback без суффикса
PROVIDER_LABEL = "RouterAPI"
AWAIT_TTL = 300  # сколько ждём сообщение с ключом после «Добавить/Заменить»

# Порядок = порядок в тексте и на кнопках
PROVIDERS: dict[str, dict] = {
    "cloudru": {
        "label": "Cloud.ru",
        "about": "нужен, чтобы агент отвечал в этом чате: запросы к моделям идут за счёт этого ключа.",
        "missing": "Ключ не задан. Без него агент в этом чате не отвечает.",
        "delete_q": "Удалить ключ Cloud.ru этого чата? Без него агент здесь перестанет отвечать.",
    },
    "routerai": {
        "label": "RouterAPI",
        "about": "нужен для категории «Видео и аудио»: генерация видео, синтез речи и музыки.",
        "missing": "Ключ не задан. Без него инструменты «Видео и аудио» не работают.",
        "delete_q": "Удалить ключ RouterAPI? Он удалится и из профиля AuGent.",
    },
}


def norm_provider(p) -> str | None:
    """Провайдер из callback/флага Redis; None — неизвестный."""
    p = (p or PROVIDER)
    if isinstance(p, bytes):
        p = p.decode("utf-8", "ignore")
    p = str(p).strip().lower()
    if p in ("1", "true"):  # очень старый флаг без провайдера
        p = PROVIDER
    return p if p in PROVIDERS else None


def label(provider: str) -> str:
    return PROVIDERS.get(provider, {}).get("label", provider)


def fmt_date(iso: str | None) -> str:
    """'2026-11-25T10:00:00+00:00' -> '25.11.2026'."""
    if not iso or len(iso) < 10:
        return ""
    return f"{iso[8:10]}.{iso[5:7]}.{iso[0:4]}"


def _md(text) -> str:
    """Экранирует markdown-символы MAX (ответ сервиса/last4 подставляются в текст)."""
    return re.sub(r"([*_`\[\]])", r"\\\1", str(text))


_esc = _md


def _b(text: str) -> str:
    return f"**{text}**"


def _item_line(item: dict) -> str:
    meta = [f"••••{_esc(item.get('last4') or '')}"]
    if fmt_date(item.get("updated_at")):
        meta.append(f"обновлён {fmt_date(item.get('updated_at'))}")
    meta.append(f"использован {fmt_date(item.get('last_used_at'))}" if item.get("last_used_at")
                else "ещё не использовался")
    return "Ключ задан: " + " · ".join(meta)


def keys_text(items: dict | None, error: str | None = None) -> str:
    """items: {provider: item}. Старый вызов с одним item (RouterAPI) тоже поддержан."""
    if items is not None and "last4" in items:
        items = {PROVIDER: items}
    items = items or {}
    lines = [_b("🔑 Ключи API"), ""]
    if error:
        lines.append(f"⚠️ {_esc(error)}")
        return "\n".join(lines)
    for i, (prov, meta) in enumerate(PROVIDERS.items()):
        if i:
            lines.append("")
        lines.append(f"{_b(meta['label'])} {meta['about']}")
        item = items.get(prov)
        lines.append(_item_line(item) if item else meta["missing"])
    return "\n".join(lines)


def await_text(provider: str = PROVIDER) -> str:
    return (f"Отправь ключ {label(provider)} одним сообщением.\n\n"
            "Сообщение с ключом я сразу удалю из чата. Ключ хранится зашифрованным, "
            "назад он не показывается.")


def delete_question(provider: str = PROVIDER) -> str:
    return PROVIDERS.get(provider, PROVIDERS[PROVIDER])["delete_q"]


def saved_note(provider: str, ok: bool, err: str | None) -> str:
    if ok:
        return f"✅ Ключ {label(provider)} сохранён."
    return f"❌ Ключ {label(provider)} не сохранён: {_esc(err or 'ошибка')}"


async def fetch_status(chats_url: str, chat_id) -> tuple[dict, str | None]:
    """({provider: item}, error | None) для личного чата."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{chats_url}/max/secrets", params={"chat_id": str(chat_id)})
        data = r.json()
    except Exception as e:
        log.warning(f"[apikeys] status fail chat={chat_id}: {type(e).__name__}")
        return {}, "Сервис ключей недоступен, попробуй позже."
    if r.status_code != 200:
        return {}, str(data.get("detail") or f"Ошибка {r.status_code}")
    items: dict[str, dict] = {}
    for x in data.get("items") or []:
        p = x.get("provider")
        if p in PROVIDERS and p not in items:
            items[p] = x
    return items, None


async def save(chats_url: str, chat_id, secret: str, provider: str = PROVIDER) -> tuple[bool, str | None]:
    try:
        async with httpx.AsyncClient(timeout=20) as client:  # Cloud.ru проверяется на auth_service
            r = await client.post(f"{chats_url}/max/secrets",
                                  json={"chat_id": str(chat_id), "provider": provider, "secret": secret})
        data = r.json()
    except Exception as e:
        # без текста исключения: в нём может оказаться тело запроса
        log.warning(f"[apikeys] save fail chat={chat_id} provider={provider}: {type(e).__name__}")
        return False, "Сервис ключей недоступен, попробуй позже."
    if r.status_code != 200:
        return False, str(data.get("detail") or f"Ошибка {r.status_code}")
    return True, None


async def delete(chats_url: str, chat_id, provider: str = PROVIDER) -> bool:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(f"{chats_url}/max/secrets/delete",
                                  json={"chat_id": str(chat_id), "provider": provider})
        return r.status_code == 200
    except Exception as e:
        log.warning(f"[apikeys] delete fail chat={chat_id} provider={provider}: {type(e).__name__}")
        return False
