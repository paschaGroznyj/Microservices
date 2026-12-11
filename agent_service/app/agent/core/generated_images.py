"""
core/generated_images.py
────────────────────────
Картинки generate_image: метаданные в таблице generated_images, бинарник в OBS.

Запись: generate_image кладёт файл в /app/generated_files/_img_keys/gi_<image_key><ext>
и заливает его в OBS обычным upload_user_file. Ключ получается
catchpm/{chat_id}/_img_keys__gi_<image_key><ext>, он хранится в generated_images.obs_key,
image_data остаётся NULL.

Чтение по image_key (превью, TG/MAX, analyze_image, upload_to_workspace, image-to-image):
  1. image_data — старые записи, сделанные до переноса в OBS;
  2. локальный файл в _img_keys (тот же инстанс, файл ещё не вычищен клинером);
  3. OBS по obs_key.
"""

from __future__ import annotations

import logging
import os

from . import obs_file_storage

log = logging.getLogger(__name__)

CACHE_DIR = os.path.join(obs_file_storage.GENERATED_FILES_ROOT, "_img_keys")
MAX_BYTES = 50 * 1024 * 1024

# Колонки для чтения картинки. image_data заполнен только у старых записей.
COLS = "image_key, file_name, mime_type, obs_key, byte_size, image_data"


def cache_path(image_key: str, ext: str) -> str:
    return os.path.join(CACHE_DIR, f"gi_{image_key}{ext or '.jpg'}")


async def store(raw: bytes, image_key: str, ext: str, chat_id) -> str | None:
    """Пишет файл в _img_keys и заливает в OBS. Возвращает obs_key или None."""
    path = cache_path(image_key, ext)
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(path, "wb") as f:
        f.write(raw)
    if chat_id is None or str(chat_id).strip() == "":
        log.warning("generated_images: нет chat_id, %s не залит в OBS", path)
        return None
    return await obs_file_storage.upload_user_file(path, chat_id)


def _get(row, key):
    try:
        return row.get(key)
    except AttributeError:
        try:
            return row[key]
        except (KeyError, IndexError):
            return None


def _cached_file(obs_key: str) -> str | None:
    name = obs_key.rsplit("/", 1)[-1].split("__", 1)[-1]
    path = os.path.join(CACHE_DIR, os.path.basename(name))
    return path if os.path.isfile(path) else None


async def row_bytes(row, max_bytes: int = MAX_BYTES) -> bytes | None:
    """Бинарник картинки по строке generated_images (см. COLS)."""
    legacy = _get(row, "image_data")
    if legacy:
        return bytes(legacy)
    obs_key = _get(row, "obs_key")
    if not obs_key:
        return None
    path = _cached_file(obs_key)
    if path:
        try:
            if os.path.getsize(path) <= max_bytes:
                with open(path, "rb") as f:
                    return f.read()
        except OSError:
            pass
    data, err = await obs_file_storage.get_object_bytes(obs_key, max_bytes)
    if err:
        log.warning("generated_images: %s не прочитан из OBS: %s", obs_key, err)
        return None
    return data


async def load(pool, where: str, *args, max_bytes: int = MAX_BYTES) -> dict | None:
    """Первая строка generated_images по условию where + бинарник.

    Возвращает {image_key, file_name, mime_type, data} или None.
    where — доверенный SQL с плейсхолдерами $1..; значения только через args.
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT {COLS} FROM generated_images WHERE {where} LIMIT 1", *args)
    if not row:
        return None
    data = await row_bytes(row, max_bytes)
    if not data:
        return None
    key = _get(row, "image_key")
    return {
        "image_key": str(key) if key else None,
        "file_name": _get(row, "file_name"),
        "mime_type": _get(row, "mime_type"),
        "data": data,
    }


async def load_by_key(pool, image_key: str, max_bytes: int = MAX_BYTES) -> dict | None:
    key = str(image_key or "").strip()
    if not key:
        return None
    return await load(pool, "image_key::text = $1", key, max_bytes=max_bytes)
