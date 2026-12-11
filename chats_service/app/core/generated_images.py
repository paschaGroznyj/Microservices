"""
core/generated_images.py
────────────────────────
Чтение картинок generate_image по image_key (превью, TG/MAX, мобилка).

В generated_images лежат метаданные и obs_key, бинарник в OBS агента
(бакет OBS_BUCKET, тот же, куда пишет agent_service). У старых записей
бинарник ещё в image_data. Если OBS недоступен, картинку отдаёт
agent_service /web/db_image.
"""

from __future__ import annotations

import logging
import os

import httpx
from aiobotocore.session import AioSession

from app.core import obs_file_storage

log = logging.getLogger(__name__)

AGENT_SERVICE_URL = os.getenv("AGENT_SERVICE_URL", "http://agent_service:9001")

_SQL = (
    "SELECT obs_key, COALESCE(byte_size, octet_length(image_data)) AS n, "
    "CASE WHEN obs_key IS NULL THEN image_data END AS image_data "
    "FROM generated_images WHERE image_key::text = $1 LIMIT 1"
)


async def _from_obs(obs_key: str) -> bytes | None:
    bucket = os.getenv("OBS_BUCKET")
    if not bucket:
        return None
    try:
        async with AioSession().create_client(**obs_file_storage._obs_params()) as client:
            resp = await client.get_object(Bucket=bucket, Key=obs_key)
            return await resp["Body"].read()
    except Exception as e:
        log.warning("[generated_images] OBS %s: %s", obs_key, e)
        return None


async def _from_agent(image_key: str) -> bytes | None:
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.get(f"{AGENT_SERVICE_URL}/web/db_image", params={"image_key": image_key})
        return r.content if r.status_code == 200 and r.content else None
    except Exception as e:
        log.warning("[generated_images] agent /web/db_image %s: %s", image_key, e)
        return None


async def load_bytes(pool, image_key, max_bytes: int | None = None) -> tuple[bytes | None, int | None]:
    """(bytes, size). bytes=None — нет картинки или size > max_bytes (size тогда известен)."""
    key = str(image_key or "").strip()
    if not key:
        return None, None
    row = await pool.fetchrow(_SQL, key)
    if not row:
        return None, None
    size = row["n"]
    if max_bytes is not None and size and size > max_bytes:
        return None, size
    if row["image_data"]:
        data = bytes(row["image_data"])
    else:
        data = (await _from_obs(row["obs_key"]) if row["obs_key"] else None) or await _from_agent(key)
    if data is not None and max_bytes is not None and len(data) > max_bytes:
        return None, len(data)
    return data, (len(data) if data is not None else size)
