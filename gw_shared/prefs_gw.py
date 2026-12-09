"""Палитра пользователя для gateway: проверка входа и подстановка в шаблон.

Палитра хранится в auth_service (user_preferences + Redis-кэш). Gateway
кладёт её в chat.html при рендере, чтобы на любом браузере и устройстве
страница сразу открывалась в цвете пользователя, а не в цвете из
localStorage этого браузера.
"""
import logging
import re

logger = logging.getLogger(__name__)

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean_palette(palette):
    """Оставляет только известные ключи с валидным HEX.

    None, если на входе не словарь. Пустой словарь означает цвет по умолчанию.
    """
    if not isinstance(palette, dict):
        return None
    out = {}
    accent = palette.get("--accent")
    if isinstance(accent, str) and _HEX.match(accent):
        out["--accent"] = accent
    return out


def validate_palette_input(palette):
    """Палитра из PUT /api/preferences. ValueError, если формат неверный."""
    cleaned = clean_palette(palette)
    if cleaned is None or (palette and cleaned != palette):
        raise ValueError('palette: ожидается {} или {"--accent": "#rrggbb"}')
    return cleaned


async def fetch_palette(client, auth_url, user_id, timeout=2.0):
    """Сохранённая палитра пользователя или None, если узнать не удалось.

    None означает «неизвестно», и фронт тогда сам спросит /api/preferences.
    """
    if not user_id:
        return None
    try:
        resp = await client.post(
            f"{auth_url}/profile/preferences/get",
            json={"user_id": user_id},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        return clean_palette((resp.json() or {}).get("palette") or {})
    except Exception as e:  # страница должна открыться и без палитры
        logger.warning("palette prefetch failed for user_id=%s: %s", user_id, e)
        return None
