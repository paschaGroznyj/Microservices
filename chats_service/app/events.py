"""События ивентов и праздников (таблица events).

  POST /events  {"user_id": 56, "type": "year_review_2026", "action": "open"|"final"|"pdf",
                 "meta": {"variant": "regular", "slides": 15}}

Одна строка на (type, user_id), действия — UPSERT:
  open  — первое открытие пишет opened_at, каждое следующее двигает last_opened_at, opens += 1;
  final — reached_final = TRUE, final_at — момент первого дохода до финальной карточки;
  pdf   — pdf_exported = TRUE, pdf_at — первая выгрузка, pdf_exports += 1.
Если «final»/«pdf» пришли без «open» (потерялся запрос), строка всё равно создаётся.

user_id приходит от гейтвея из сессии, снаружи ручка не публикуется. Новый ивент —
новая регулярка в EVENT_TYPES; набор действий общий.
"""
import json
import logging
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter()
logger = logging.getLogger(__name__)
_pool = None

EVENT_TYPES = (
    re.compile(r"^year_review_20\d\d$"),
)
ACTIONS = ("open", "final", "pdf")
# что из meta клиента сохраняем: ключ → проверка значения
_META = {
    "variant": lambda v: isinstance(v, str) and re.fullmatch(r"[a-z_]{1,16}", v) is not None,
    "slides": lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 50,
}

DDL = """
CREATE TABLE IF NOT EXISTS events (
    id             BIGSERIAL    PRIMARY KEY,
    event_type     VARCHAR(64)  NOT NULL,
    user_id        INTEGER      NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    opened_at      TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_opened_at TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    opens          INTEGER      NOT NULL DEFAULT 0,
    reached_final  BOOLEAN      NOT NULL DEFAULT FALSE,
    final_at       TIMESTAMPTZ,
    pdf_exported   BOOLEAN      NOT NULL DEFAULT FALSE,
    pdf_at         TIMESTAMPTZ,
    pdf_exports    INTEGER      NOT NULL DEFAULT 0,
    meta           JSONB        NOT NULL DEFAULT '{}'::jsonb,
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_events_type_user UNIQUE (event_type, user_id)
);
CREATE INDEX IF NOT EXISTS ix_events_type_opened ON events (event_type, opened_at);
"""

# $1 user_id, $2 event_type, $3 meta (jsonb). Строка на (тип, пользователь).
_SQL = {
    "open": """
        INSERT INTO events (event_type, user_id, opens, meta)
        VALUES ($2, $1, 1, $3::jsonb)
        ON CONFLICT (event_type, user_id) DO UPDATE SET
            last_opened_at = CURRENT_TIMESTAMP,
            opens = events.opens + 1,
            meta = events.meta || EXCLUDED.meta,
            updated_at = CURRENT_TIMESTAMP
    """,
    "final": """
        INSERT INTO events (event_type, user_id, reached_final, final_at, meta)
        VALUES ($2, $1, TRUE, CURRENT_TIMESTAMP, $3::jsonb)
        ON CONFLICT (event_type, user_id) DO UPDATE SET
            reached_final = TRUE,
            final_at = COALESCE(events.final_at, CURRENT_TIMESTAMP),
            meta = events.meta || EXCLUDED.meta,
            updated_at = CURRENT_TIMESTAMP
    """,
    "pdf": """
        INSERT INTO events (event_type, user_id, pdf_exported, pdf_at, pdf_exports, meta)
        VALUES ($2, $1, TRUE, CURRENT_TIMESTAMP, 1, $3::jsonb)
        ON CONFLICT (event_type, user_id) DO UPDATE SET
            pdf_exported = TRUE,
            pdf_at = COALESCE(events.pdf_at, CURRENT_TIMESTAMP),
            pdf_exports = events.pdf_exports + 1,
            meta = events.meta || EXCLUDED.meta,
            updated_at = CURRENT_TIMESTAMP
    """,
}


def bind(pool) -> None:
    global _pool
    _pool = pool


async def ensure_schema(pool) -> None:
    """Таблица есть в postgres/sql/02_chats/09_events.sql; здесь — для базы без пересоздания postgres."""
    async with pool.acquire() as c:
        await c.execute(DDL)


def _ready():
    if _pool is None:
        raise HTTPException(status_code=503, detail="db not ready")
    return _pool


def known_type(t: str) -> bool:
    return isinstance(t, str) and any(p.match(t) for p in EVENT_TYPES)


def clean_meta(meta) -> dict:
    if not isinstance(meta, dict):
        return {}
    return {k: v for k, v in meta.items() if k in _META and _META[k](v)}


class EventIn(BaseModel):
    user_id: int = Field(..., ge=1)
    type: str = Field(..., max_length=64)
    action: str = Field(..., max_length=16)
    meta: dict | None = None


async def record(conn, user_id: int, event_type: str, action: str, meta: dict | None = None) -> None:
    if not known_type(event_type):
        raise ValueError(f"unknown event type {event_type!r}")
    if action not in _SQL:
        raise ValueError(f"unknown action {action!r}")
    await conn.execute(_SQL[action], int(user_id), event_type,
                       json.dumps(clean_meta(meta), ensure_ascii=False))


@router.post("/events")
async def post_event(body: EventIn):
    if not known_type(body.type):
        raise HTTPException(status_code=400, detail="unknown event type")
    if body.action not in ACTIONS:
        raise HTTPException(status_code=400, detail="unknown action")
    pool = _ready()
    try:
        async with pool.acquire() as conn:
            await record(conn, body.user_id, body.type, body.action, body.meta)
    except Exception as e:
        logger.error(f"[events] uid={body.user_id} {body.type}/{body.action}: {e!r}")
        raise HTTPException(status_code=500, detail="event not saved")
    return {"ok": True}
