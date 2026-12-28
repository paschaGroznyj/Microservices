"""Снеговики из новогоднего снега над профилем (схема snow, таблица snow.snowmen).

  POST /snowmen  {"user_id": 56}  — одна строка = один собранный снеговик.

Когда слать, решает клиент (api_gateway/static/js/start-snow.js) по логике
claude.ai: balls.countNewSnowman() срабатывает, когда голова простояла на стеке
дольше 0,5 с и ни один шар стека ещё не учтён; после этого шары стека помечаются
учтёнными. user_id приходит от гейтвея из сессии, снаружи ручка не публикуется.
Сколько собрано — считаем строки:
  SELECT count(*) FROM snow.snowmen WHERE user_id = 56;
"""
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter()
logger = logging.getLogger(__name__)
_pool = None

# То же, что postgres/sql/02_chats/10_snowmen.sql.
DDL = """
CREATE SCHEMA IF NOT EXISTS snow;
CREATE TABLE IF NOT EXISTS snow.snowmen (
    id         BIGSERIAL    PRIMARY KEY,
    user_id    INTEGER      NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_snowmen_user_created ON snow.snowmen (user_id, created_at);
"""

INSERT = "INSERT INTO snow.snowmen (user_id) VALUES ($1)"


def bind(pool) -> None:
    global _pool
    _pool = pool


async def ensure_schema(pool) -> None:
    """Схема есть в postgres/sql/02_chats/10_snowmen.sql; здесь — для базы без пересоздания postgres."""
    async with pool.acquire() as c:
        await c.execute(DDL)


class SnowmanIn(BaseModel):
    user_id: int = Field(..., ge=1)


@router.post("/snowmen")
async def post_snowman(body: SnowmanIn):
    if _pool is None:
        raise HTTPException(status_code=503, detail="db not ready")
    try:
        async with _pool.acquire() as conn:
            await conn.execute(INSERT, body.user_id)
    except Exception as e:
        logger.error(f"[snowmen] uid={body.user_id}: {e!r}")
        raise HTTPException(status_code=500, detail="snowman not saved")
    return {"ok": True}
