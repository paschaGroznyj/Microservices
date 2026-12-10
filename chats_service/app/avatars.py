"""Аватары пользователей: таблица user_avatars + исходники в OBS.

POST   /avatars/{user_id}             сырое тело картинки (JPG/PNG/WebP/GIF, до 10 МБ, сторона от 128 px)
                                      → пересохраняем в WebP до 512×512 без EXIF, OBS catchpm/avatars/{uid}/{sha10}.webp
DELETE /avatars/{user_id}             убрать фото (объект в OBS остаётся, на него больше никто не ссылается)
GET    /avatars?ids=1,2,3             {"avatars": {"1": {"url": "/api/avatars/1/<sha>.webp"}}} — только у кого есть фото
GET    /avatars/{user_id}/{sha}.webp  байты текущего фото; sha не совпал с текущим → 404

user_id приходит от гейтвея (тот берёт его из сессии), снаружи сюда не ходят.
Адрес меняется вместе с sha, поэтому картинку можно кэшировать навсегда.
"""
import asyncio
import hashlib
import io
import logging
import re

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from app.core import obs_file_storage

router = APIRouter()
logger = logging.getLogger(__name__)
_pool = None

MAX_BYTES = 10 * 1024 * 1024
MIN_SIDE = 128
OUT_SIDE = 512
MAX_PIXELS = 40_000_000          # защита от «бомб»: 40 Мп хватает любой камере
MAX_IDS = 100
FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "GIF"}
IMMUTABLE = "public, max-age=31536000, immutable"
_SHA_RE = re.compile(r"^[0-9a-f]{10}$")

DDL = """
CREATE TABLE IF NOT EXISTS user_avatars (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    obs_key    TEXT NOT NULL,
    sha        VARCHAR(10) NOT NULL,
    size_bytes INTEGER NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def bind(pool) -> None:
    global _pool
    _pool = pool


async def ensure_schema(pool) -> None:
    """Таблица есть в postgres/sql/02_chats/08_user_avatars.sql; здесь — для базы без пересоздания postgres."""
    async with pool.acquire() as c:
        await c.execute(DDL)


def _ready():
    if _pool is None:
        raise HTTPException(status_code=503, detail="db not ready")
    return _pool


def url_of(user_id: int, sha: str) -> str:
    return f"/api/avatars/{user_id}/{sha}.webp"


def obs_key_of(user_id: int, sha: str) -> str:
    return f"catchpm/avatars/{user_id}/{sha}.webp"


def normalize(raw: bytes) -> bytes:
    """Картинка → WebP до 512×512, квадрат по центру, без EXIF. Ошибка → ValueError с текстом для пользователя."""
    from PIL import Image, ImageOps
    try:
        im = Image.open(io.BytesIO(raw))
        fmt, (w, h) = im.format, im.size
    except Exception:
        raise ValueError("Не удалось открыть картинку")
    if fmt not in FORMATS:
        raise ValueError("Нужна картинка JPG, PNG, WebP или GIF")
    if w * h > MAX_PIXELS:
        raise ValueError("Картинка слишком большая")
    if min(w, h) < MIN_SIDE:
        raise ValueError(f"Нужно хотя бы {MIN_SIDE}×{MIN_SIDE} px")
    try:
        im.seek(0)                      # GIF/APNG: первый кадр
        im.load()
        im = ImageOps.exif_transpose(im)
        alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        im = im.convert("RGBA" if alpha else "RGB")
        s = min(im.size)
        left, top = (im.width - s) // 2, (im.height - s) // 2
        im = im.crop((left, top, left + s, top + s))
        if s > OUT_SIDE:
            im = im.resize((OUT_SIDE, OUT_SIDE), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "WEBP", quality=88, method=6)
        return out.getvalue()
    except Exception as e:
        logging.warning(f"avatar normalize: {e}")
        raise ValueError("Не удалось обработать картинку")


def _uid(user_id: int) -> int:
    if user_id <= 0:
        raise HTTPException(status_code=400, detail="bad user_id")
    return user_id


async def _notify(uid: int, sha: str | None) -> None:
    """Сообщить всем открытым вкладкам, что у uid сменилось фото (sha=None — удалено).

    Идёт по шине общего чата (Kafka group-chat-messages -> оба гейтвея -> WS/SSE комнаты
    global, на неё подписан каждый открытый интерфейс). Клиент по событию заново делает
    GET /api/avatars?ids=uid. Сбой шины фото не откатывает: остальные увидят его после F5.
    """
    try:
        from app import group_chat
        await asyncio.to_thread(group_chat._broadcast_event, "global",
                                {"event": "avatar", "user_id": uid, "sha": sha})
    except Exception as e:
        logger.warning(f"[avatars] notify uid={uid} failed: {e!r}")


@router.post("/avatars/{user_id}")
async def upload_avatar(user_id: int, request: Request):
    uid = _uid(user_id)
    pool = _ready()
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="Файл больше 10 МБ")
    if not raw:
        raise HTTPException(status_code=400, detail="Пустой файл")
    try:
        body = normalize(bytes(raw))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    sha = hashlib.sha256(body).hexdigest()[:10]
    key = obs_key_of(uid, sha)
    if not await obs_file_storage.upload_bytes(key, body, content_type="image/webp", cache_control=IMMUTABLE):
        raise HTTPException(status_code=502, detail="Хранилище недоступно")
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO user_avatars (user_id, obs_key, sha, size_bytes, updated_at)
               VALUES ($1, $2, $3, $4, CURRENT_TIMESTAMP)
               ON CONFLICT (user_id) DO UPDATE
               SET obs_key = EXCLUDED.obs_key, sha = EXCLUDED.sha,
                   size_bytes = EXCLUDED.size_bytes, updated_at = CURRENT_TIMESTAMP""",
            uid, key, sha, len(body))
    await _notify(uid, sha)
    return {"url": url_of(uid, sha), "size_bytes": len(body)}


@router.delete("/avatars/{user_id}")
async def delete_avatar(user_id: int):
    uid = _uid(user_id)
    async with _ready().acquire() as c:
        await c.execute("DELETE FROM user_avatars WHERE user_id = $1", uid)
    await _notify(uid, None)
    return {"ok": True}


def parse_ids(ids: str) -> list[int]:
    out: list[int] = []
    for p in (ids or "").split(","):
        p = p.strip()
        if not p:
            continue
        if not p.isdigit() or len(p) > 10:
            raise HTTPException(status_code=400, detail="bad ids")
        v = int(p)
        if v > 0 and v not in out:
            out.append(v)
    if len(out) > MAX_IDS:
        raise HTTPException(status_code=400, detail=f"не больше {MAX_IDS} ids")
    return out


@router.get("/avatars")
async def list_avatars(ids: str = Query("")):
    uids = parse_ids(ids)
    if not uids:
        return {"avatars": {}}
    async with _ready().acquire() as c:
        rows = await c.fetch("SELECT user_id, sha FROM user_avatars WHERE user_id = ANY($1::int[])", uids)
    return {"avatars": {str(r["user_id"]): {"url": url_of(r["user_id"], r["sha"])} for r in rows}}


@router.get("/avatars/{user_id}/{sha}.webp")
async def avatar_image(user_id: int, sha: str):
    uid = _uid(user_id)
    if not _SHA_RE.match(sha):
        raise HTTPException(status_code=404, detail="Фото не найдено")
    async with _ready().acquire() as c:
        key = await c.fetchval("SELECT obs_key FROM user_avatars WHERE user_id = $1 AND sha = $2", uid, sha)
    if not key:
        raise HTTPException(status_code=404, detail="Фото не найдено")
    body = await obs_file_storage.download_bytes(key)
    if not body:
        raise HTTPException(status_code=502, detail="Хранилище недоступно")
    return Response(content=body, media_type="image/webp", headers={"Cache-Control": IMMUTABLE})
