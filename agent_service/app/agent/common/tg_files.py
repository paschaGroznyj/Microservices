"""Вложения ответа агента для Telegram/MAX: как передать байты через Kafka.

Брокер принимает сообщения примерно до 1 МБ (MessageSizeTooLargeError).
Мелкие файлы и картинки идут inline (file_b64), крупные только ссылкой
file_url: chats-consumer/бот сами скачают их с /web/file (диск агента или OBS).
"""
import base64
import logging
import os
from urllib.parse import quote

TG_MAX_FILE = 20 * 1024 * 1024
FILE_DROPPED_NOTE = "Файл не удалось приложить: слишком большое сообщение."


def inline_max() -> int:
    return int(os.getenv("TG_INLINE_B64_MAX", str(700 * 1024)))


def file_url_for(path: str, chat_id) -> str:
    return f"/web/file?path={quote(path)}&chat_id={quote(str(chat_id))}"


def tg_file_payload(path: str, size: int, chat_id, limit: int | None = None) -> dict:
    """Поля доставки для файла с диска агента, kind не важен (картинки тоже).

    {} — файл больше лимита Telegram (20 МБ), не отправляем.
    """
    limit = inline_max() if limit is None else limit
    if size > TG_MAX_FILE:
        logging.warning(f"[telegram] файл {path} = {size} байт > 20MB, не влезает в лимит TG, пропускаю")
        return {}
    if size <= limit:
        with open(path, "rb") as fh:
            return {"file_b64": base64.b64encode(fh.read()).decode("ascii")}
    logging.info(
        f"[telegram] файл {path} = {size} байт > {limit}, уходит через file_url "
        f"(бот скачает с /web/file, Kafka лёгкая)"
    )
    return {"file_url": file_url_for(path, chat_id)}


def strip_inline_files(files, chat_id) -> tuple[list | None, int]:
    """Запасной путь после MessageSizeTooLargeError: убрать file_b64.

    Файл с путём на диске переводим на file_url, остальные теряют байты
    (image_key сгенерированных картинок остаётся, consumer дочитает их из БД).
    Возвращает (новый список, сколько файлов осталось без способа доставки).
    """
    if not files:
        return files, 0
    out, lost = [], 0
    for f in files:
        f = dict(f)
        if f.pop("file_b64", None) is not None:
            if f.get("path"):
                f["file_url"] = file_url_for(f["path"], chat_id)
            elif not f.get("image_key"):
                lost += 1
        out.append(f)
    return out, lost
