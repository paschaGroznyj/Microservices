"""Общая ошибка владения TG/MAX-чатом (upsert_chat в telegram_db/max_db)."""


class ChatOwnerConflict(Exception):
    """chat_id уже встроен другим web-пользователем."""
