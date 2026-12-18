"""
chats_service/app/db/max_db.py
──────────────────────────────
Слой БД для интеграции мессенджера MAX (аналог telegram_db, ядро).

Таблицы (отдельные от telegram_* — полная изоляция от живого TG):
  max_chats          — allow-list MAX-чатов
  max_chat_settings  — per-chat настройки (модель, тулы, кастомный промпт)

chat_id MAX храним как TEXT (совпадает с chats.chat_id).
"""
import asyncio
from datetime import datetime
CURRENT_SESSION_TEXT_SQL = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = '{table}'
          AND column_name = 'current_session_id' AND data_type = 'uuid'
    ) THEN
        ALTER TABLE {table}
            ALTER COLUMN current_session_id TYPE TEXT USING current_session_id::text;
    END IF;
END $$
"""
try:
    from zoneinfo import ZoneInfo
except ImportError:
    pass

import json
import logging

import asyncpg

from app.core.config import DB_PASSWORD, DB_HOST, DB_PORT, DB_USER, DB_NAME
from app.trigger_owner import owner_fields_for_patch

log = logging.getLogger("max_db")

MAX_MEMBERS_SCHEMA_SQL = (
    "ALTER TABLE max_chat_members ADD COLUMN IF NOT EXISTS last_name TEXT",
    """DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'max_chat_members'
          AND column_name = 'created_at'
    ) THEN
        ALTER TABLE max_chat_members ADD COLUMN created_at TIMESTAMPTZ;
        UPDATE max_chat_members SET created_at = last_seen;
        ALTER TABLE max_chat_members ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;
    END IF;
END $$""",
    # до фикса бот писал «Имя Фамилия» в username; @-тега у MAX нет
    "UPDATE max_chat_members SET username = NULL WHERE username = first_name",
)

_SETTINGS_FIELDS = {
    "system_prompt", "agent_name", "chat_title", "agent_model", "selected_tools",
    "trigger_mode", "orchestrator_context_n", "proactive_enabled", "timezone_name",
}



from app.chat_owner import ChatOwnerConflict  # noqa: E402


class MaxDB:
    def __init__(self, pool: asyncpg.Pool | None = None):
        self.pool = pool

    async def init_db_pool(self):
        if self.pool is not None:
            await self._ensure_schema()
            return
        for attempt in range(1, 6):
            try:
                self.pool = await asyncpg.create_pool(
                    user=DB_USER, password=DB_PASSWORD, host=DB_HOST,
                    port=DB_PORT, database=DB_NAME, min_size=2, max_size=10,
                    command_timeout=60, timeout=60,
                )
                await self._ensure_schema()
                return
            except Exception:
                if attempt < 5:
                    await asyncio.sleep(2.0 * attempt)
                else:
                    raise

    async def _ensure_schema(self):
        # Base tables are managed by postgres/sql/02_chats/03_messengers_tg_max.sql.
        # Upgrade an existing settings table when chats_service starts as well.
        async with self.pool.acquire() as conn:
            await conn.execute(
                "ALTER TABLE max_chat_settings "
                "ADD COLUMN IF NOT EXISTS current_session_id TEXT"
            )
            # 0006bc4 создавал UUID-колонку; физический ID группы в неё не влезает.
            await conn.execute(CURRENT_SESSION_TEXT_SQL.format(table="max_chat_settings"))
            # Автор триггера: web | tg | max (права автотриггера, см. update_trigger).
            await conn.execute(
                "ALTER TABLE max_triggers ADD COLUMN IF NOT EXISTS added_by_source TEXT"
            )
            for q in MAX_MEMBERS_SCHEMA_SQL:
                await conn.execute(q)
            # Название чата для веб-UI (в /start бота не показывается).
            await conn.execute(
                "ALTER TABLE max_chat_settings "
                "ADD COLUMN IF NOT EXISTS chat_title TEXT"
            )

    async def upsert_chat(self, chat_id: str, added_by_user_id: int | None) -> dict:
        chat_id = str(chat_id).strip()
        try:
            chat_type = "group" if int(chat_id) < 0 else "private"
        except ValueError:
            chat_type = "group"
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow("""
                    INSERT INTO max_chats (chat_id, chat_type, is_active, added_by_user_id)
                    VALUES ($1, $2, TRUE, $3)
                    ON CONFLICT (chat_id) DO UPDATE
                        SET is_active = TRUE,
                            chat_type = EXCLUDED.chat_type,
                            added_by_user_id = COALESCE(max_chats.added_by_user_id,
                                                        EXCLUDED.added_by_user_id),
                            updated_at = CURRENT_TIMESTAMP
                        WHERE max_chats.added_by_user_id IS NULL
                           OR EXCLUDED.added_by_user_id IS NULL
                           OR max_chats.added_by_user_id = EXCLUDED.added_by_user_id
                    RETURNING chat_id, chat_type, is_active, added_by_user_id;
                """, chat_id, chat_type, added_by_user_id)
                if row is None:
                    # chat_id уже встроен другим пользователем: владельца не меняем
                    raise ChatOwnerConflict(chat_id)
                await conn.execute("""
                    INSERT INTO max_chat_settings (chat_id)
                    VALUES ($1) ON CONFLICT (chat_id) DO NOTHING;
                """, chat_id)
        await self.ensure_default_alarm_triggers(chat_id, added_by_user_id)
        return dict(row)

    async def deactivate_chat(self, chat_id: str) -> bool:
        async with self.pool.acquire() as conn:
            res = await conn.execute(
                "UPDATE max_chats SET is_active=FALSE, updated_at=CURRENT_TIMESTAMP WHERE chat_id=$1",
                str(chat_id),
            )
        return res.endswith("1")

    async def list_active_chat_ids(self) -> list[str]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT chat_id FROM max_chats WHERE is_active=TRUE")
        return [r["chat_id"] for r in rows]

    async def list_chats_with_settings(self, user_id: int | None = None) -> list[dict]:
        async with self.pool.acquire() as conn:
            base = """
                SELECT c.chat_id, c.chat_type, c.is_active, c.added_by_user_id,
                       c.created_at, c.updated_at,
                       s.system_prompt, s.agent_name, s.chat_title, s.agent_model,
                       s.selected_tools, s.trigger_mode,
                       s.orchestrator_context_n, s.proactive_enabled, s.timezone_name
                FROM max_chats c
                LEFT JOIN max_chat_settings s ON s.chat_id = c.chat_id
                WHERE c.is_active = TRUE
            """
            if user_id is not None:
                rows = await conn.fetch(base + " AND c.added_by_user_id=$1 ORDER BY c.created_at DESC", user_id)
            else:
                rows = await conn.fetch(base + " ORDER BY c.created_at DESC")
        out = []
        for row in rows:
            d = dict(row)
            if isinstance(d.get("selected_tools"), str):
                try:
                    d["selected_tools"] = json.loads(d["selected_tools"])
                except Exception:
                    d["selected_tools"] = None
            d["settings"] = {
                "system_prompt": d.pop("system_prompt", None),
                "agent_name": d.pop("agent_name", None),
                "chat_title": d.pop("chat_title", None),
                "agent_model": d.pop("agent_model", None),
                "selected_tools": d.pop("selected_tools", None),
                "trigger_mode": d.pop("trigger_mode", None),
                "orchestrator_context_n": d.pop("orchestrator_context_n", None),
                "proactive_enabled": d.pop("proactive_enabled", None),
                "timezone_name": d.pop("timezone_name", None) or "Europe/Moscow",
            }
            out.append(d)
        return out

    async def is_allowed(self, chat_id: str) -> bool:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT 1 FROM max_chats WHERE chat_id=$1 AND is_active=TRUE", str(chat_id)
            )
        return row is not None

    async def get_settings(self, chat_id: str) -> dict | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM max_chat_settings WHERE chat_id=$1", str(chat_id)
            )
        if not row:
            return None
        d = dict(row)
        if isinstance(d.get("selected_tools"), str):
            try:
                d["selected_tools"] = json.loads(d["selected_tools"])
            except Exception:
                d["selected_tools"] = None
        return d

    async def get_current_session(self, chat_id: str) -> dict | None:
        """None means unknown/inactive chat or missing settings; session_id may be NULL."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT s.current_session_id AS session_id
                FROM max_chat_settings s
                JOIN max_chats c ON c.chat_id = s.chat_id
                WHERE s.chat_id = $1 AND c.is_active = TRUE
            """, str(chat_id))
        return dict(row) if row is not None else None

    async def set_current_session(
        self, chat_id: str, session_id: str, only_if_unset: bool = False,
    ) -> dict | None:
        """Persist a candidate, or return the winner of concurrent initialization.

        Never inserts settings or allow-list entries. COALESCE runs under the
        UPDATE row lock, so an initializer cannot overwrite a menu selection.
        """
        value = "COALESCE(s.current_session_id, $2::text)" if only_if_unset else "$2::text"
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                UPDATE max_chat_settings AS s
                SET current_session_id = {value}, updated_at = CURRENT_TIMESTAMP
                FROM max_chats AS c
                WHERE s.chat_id = $1 AND c.chat_id = s.chat_id AND c.is_active = TRUE
                RETURNING s.current_session_id AS session_id
            """, str(chat_id), str(session_id))
        return dict(row) if row is not None else None

    async def update_settings(self, chat_id: str, **fields) -> dict | None:
        sets, args, i = [], [], 1
        for k, v in fields.items():
            if k not in _SETTINGS_FIELDS:
                continue
            if k == "selected_tools" and v is not None:
                v = json.dumps(v)
            sets.append(f"{k}=${i}")
            args.append(v)
            i += 1
        if not sets:
            return await self.get_settings(chat_id)
        sets.append("updated_at=CURRENT_TIMESTAMP")
        args.append(str(chat_id))
        async with self.pool.acquire() as conn:
            await conn.execute(
                f"UPDATE max_chat_settings SET {', '.join(sets)} WHERE chat_id=${i}", *args
            )
        return await self.get_settings(chat_id)

    async def upsert_member(self, chat_id: str, user_id: int,
                            username: str | None, first_name: str | None,
                            is_bot: bool = False, last_name: str | None = None) -> None:
        """Лог каждого, кто писал боту. created_at не трогаем: это первое появление.

        username у MAX обычно пуст, пишем как пришёл (это же чистит старое
        «Имя Фамилия»); имя и фамилию пустыми значениями не затираем."""
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO max_chat_members
                    (chat_id, user_id, username, first_name, last_name, is_bot, last_seen)
                VALUES ($1, $2, $3, $4, $5, $6, CURRENT_TIMESTAMP)
                ON CONFLICT (chat_id, user_id) DO UPDATE
                    SET username   = EXCLUDED.username,
                        first_name = COALESCE(EXCLUDED.first_name, max_chat_members.first_name),
                        last_name  = COALESCE(EXCLUDED.last_name, max_chat_members.last_name),
                        is_bot     = EXCLUDED.is_bot,
                        last_seen  = CURRENT_TIMESTAMP;
            """, str(chat_id), int(user_id), username, first_name, last_name, bool(is_bot))

    async def get_random_member(self, chat_id: str) -> dict | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT user_id, username, first_name FROM max_chat_members "
                "WHERE chat_id=$1 AND is_bot=FALSE ORDER BY random() LIMIT 1",
                str(chat_id))
            return dict(row) if row else None

    async def list_proactive_chats(self) -> list[dict]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT c.chat_id, c.chat_type
                FROM max_chats c
                JOIN max_chat_settings s ON s.chat_id = c.chat_id
                WHERE c.is_active = TRUE AND s.proactive_enabled = TRUE
            """)
        return [dict(r) for r in rows]

    async def list_triggers(self, chat_id: str) -> list[dict]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, chat_id, added_by_user_id, added_by_source, kind, title,
                       time_msk, days_of_week, trigger_date, prompt, preset_key,
                       addressed, is_active, last_fired_at, created_at, updated_at
                FROM max_triggers
                WHERE chat_id = $1
                ORDER BY kind, time_msk
            """, chat_id)
        return [dict(r) for r in rows]

    async def create_trigger(self, chat_id: str, added_by_user_id: int | None,
                             kind: str, time_msk: str, title: str | None = None,
                             days_of_week: list | None = None, trigger_date=None,
                             prompt: str | None = None, preset_key: str | None = None,
                             addressed: bool = False,
                             added_by_source: str | None = None) -> dict:
        if preset_key is not None:
            conflict = "(chat_id, preset_key) WHERE preset_key IS NOT NULL"
        else:
            conflict = ("(chat_id, kind, time_msk, COALESCE(title,''), "
                        "COALESCE(trigger_date,'0001-01-01'::date)) "
                        "WHERE preset_key IS NULL")
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                INSERT INTO max_triggers
                    (chat_id, added_by_user_id, kind, title, time_msk,
                     days_of_week, trigger_date, prompt, preset_key, addressed,
                     added_by_source)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                ON CONFLICT {conflict} DO UPDATE SET
                    added_by_user_id = EXCLUDED.added_by_user_id,
                    added_by_source  = EXCLUDED.added_by_source,
                    days_of_week     = EXCLUDED.days_of_week,
                    trigger_date     = EXCLUDED.trigger_date,
                    prompt           = EXCLUDED.prompt,
                    addressed        = EXCLUDED.addressed,
                    updated_at       = CURRENT_TIMESTAMP
                RETURNING id, chat_id, added_by_user_id, added_by_source, kind, title,
                          time_msk, days_of_week, trigger_date, prompt, preset_key,
                          addressed, is_active, last_fired_at, created_at, updated_at
            """, chat_id, added_by_user_id, kind, title, time_msk,
                 days_of_week, trigger_date, prompt, preset_key, addressed,
                 added_by_source)
        return dict(row)

    async def update_trigger(self, trigger_id: int, **fields) -> dict | None:
        allowed = {"kind", "title", "time_msk", "days_of_week",
                   "trigger_date", "prompt", "preset_key", "addressed", "is_active",
                   "added_by_user_id", "added_by_source"}
        fields = owner_fields_for_patch(fields)
        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                vals.append(v)
                sets.append(f"{k} = ${len(vals)}")
        if not sets:
            return None
        vals.append(trigger_id)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                UPDATE max_triggers
                SET {', '.join(sets)}, updated_at = CURRENT_TIMESTAMP
                WHERE id = ${len(vals)}
                RETURNING id, chat_id, added_by_user_id, added_by_source, kind, title,
                          time_msk, days_of_week, trigger_date, prompt, preset_key,
                          addressed, is_active, last_fired_at, created_at, updated_at
            """, *vals)
        return dict(row) if row else None

    async def delete_trigger(self, trigger_id: int) -> bool:
        async with self.pool.acquire() as conn:
            res = await conn.execute("DELETE FROM max_triggers WHERE id = $1", trigger_id)
        return res.endswith("1")

    async def scan_due_triggers(self, now_utc: datetime) -> list[dict]:
        GRACE_SEC = 120
        MSK = ZoneInfo("Europe/Moscow")
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT t.id, t.chat_id, t.kind, t.title, t.time_msk,
                       t.days_of_week, t.trigger_date, t.prompt, t.preset_key,
                       t.addressed, c.chat_type, s.timezone_name, t.last_fired_at
                FROM max_triggers t
                JOIN max_chats c ON c.chat_id = t.chat_id
                JOIN max_chat_settings s ON s.chat_id = t.chat_id
                WHERE t.is_active = TRUE
                  AND c.is_active = TRUE
                  AND s.proactive_enabled = TRUE
            """)
        due = []
        for row in rows:
            d = dict(row)
            hhmm = d.get("time_msk")
            if not hhmm:
                continue
            try:
                hh, mm = [int(x) for x in str(hhmm).split(":")]
            except Exception:
                continue
            tz_name = (d.get("timezone_name") or "Europe/Moscow").strip()
            try:
                chat_tz = ZoneInfo(tz_name)
            except Exception:
                chat_tz = MSK
            now_chat = now_utc.astimezone(chat_tz)
            scheduled = now_chat.replace(hour=hh, minute=mm, second=0, microsecond=0)
            delta = (now_chat - scheduled).total_seconds()
            if delta < 0 or delta >= GRACE_SEC:
                continue
            if d.get("kind") == "recurring":
                days = d.get("days_of_week") or []
                if days and now_chat.isoweekday() not in days:
                    continue
            elif d.get("kind") == "once":
                td = d.get("trigger_date")
                if td != now_chat.date():
                    continue
            else:
                continue
            lf = d.get("last_fired_at")
            if lf is not None:
                try:
                    lf_chat = lf.astimezone(chat_tz)
                    if lf_chat >= scheduled:
                        continue
                except Exception:
                    pass
            d["fire_stamp"] = scheduled.strftime("%Y%m%d%H%M")
            d.pop("timezone_name", None)
            due.append(d)
        return due

    async def mark_trigger_fired(self, trigger_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE max_triggers
                SET last_fired_at = CURRENT_TIMESTAMP,
                    is_active = CASE WHEN kind = 'once' THEN FALSE ELSE is_active END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = $1
            """, trigger_id)

    async def get_trigger(self, trigger_id: int) -> dict | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT id, chat_id, added_by_user_id, added_by_source, kind, title,
                       time_msk, days_of_week, trigger_date, prompt, preset_key,
                       addressed, is_active, last_fired_at, created_at, updated_at
                FROM max_triggers
                WHERE id = $1
            """, trigger_id)
        return dict(row) if row else None

    async def ensure_default_alarm_triggers(self, chat_id: str, added_by_user_id: int | None = None) -> None:
        defaults = [
            ("breakfast", "Завтрак", "09:00"),
            ("lunch", "Обед", "13:00"),
            ("dinner", "Ужин", "18:00"),
        ]
        added_by_source = "web" if added_by_user_id is not None else None
        async with self.pool.acquire() as conn:
            for preset_key, title, time_msk in defaults:
                await conn.execute("""
                    INSERT INTO max_triggers
                        (chat_id, added_by_user_id, added_by_source, kind, title, time_msk,
                         days_of_week, trigger_date, prompt, preset_key, addressed, is_active)
                    VALUES ($1,$2,$3,'recurring',$4,$5,NULL,NULL,NULL,$6,FALSE,TRUE)
                    ON CONFLICT (chat_id, preset_key) WHERE preset_key IS NOT NULL DO NOTHING
                """, str(chat_id), added_by_user_id, added_by_source, title, time_msk, preset_key)


    async def get_alarm_trigger(self, chat_id: str, preset_key: str) -> dict | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT id, chat_id, added_by_user_id, added_by_source, kind, title,
                       time_msk, days_of_week, trigger_date, prompt, preset_key,
                       addressed, is_active, last_fired_at, created_at, updated_at
                FROM max_triggers
                WHERE chat_id = $1 AND preset_key = $2
            """, str(chat_id), preset_key)
        return dict(row) if row else None
