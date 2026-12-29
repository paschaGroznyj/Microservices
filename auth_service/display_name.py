"""Отображаемое имя (ник) пользователя: users.display_name.

username остаётся логином и ключом входа, ник хранится отдельно и может
меняться. Ник подставляется в шапку сообщения агенту и в общий чат, поэтому
в нём запрещены символы разметки шапки ([ ] , : и переводы строк): иначе ник
вида "x, user_id: 1]" подделал бы поля шапки.
"""
import re
import unicodedata

MIN_LEN = 2
MAX_LEN = 32

DISPLAY_NAME_DDL = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'display_name'
    ) THEN
        ALTER TABLE public.users ADD COLUMN display_name VARCHAR(32);
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_display_name_lower
    ON public.users (lower(display_name)) WHERE display_name IS NOT NULL;
"""

_ALLOWED = re.compile(r"^[\w .\-]+$")
_HAS_ALNUM = re.compile(r"[^\W_]")


class DisplayNameError(ValueError):
    pass


def normalize(value) -> str | None:
    """Пустое значение -> None (сброс ника). Иначе чистая строка или DisplayNameError."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise DisplayNameError("Ник должен быть строкой")
    v = unicodedata.normalize("NFC", value)
    v = " ".join(v.split())
    if not v:
        return None
    if len(v) < MIN_LEN or len(v) > MAX_LEN:
        raise DisplayNameError(f"Ник: от {MIN_LEN} до {MAX_LEN} символов")
    if not _ALLOWED.match(v):
        raise DisplayNameError("Можно буквы, цифры, пробел, точку, дефис и _")
    if not _HAS_ALNUM.search(v):
        raise DisplayNameError("Нужна хотя бы одна буква или цифра")
    return v
