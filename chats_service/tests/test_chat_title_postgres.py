"""chat_title в *_chat_settings: апгрейд схемы, запись, список для веб-UI (реальный PostgreSQL).

Запуск: CHATS_TEST_POSTGRES_DSN=postgresql://... pytest tests/test_chat_title_postgres.py
"""
import asyncio
import os
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest

from app.db.telegram_db import TelegramDB
from app.db.max_db import MaxDB

DSN = os.getenv("CHATS_TEST_POSTGRES_DSN")
SQL_PATH = Path(__file__).resolve().parents[2] / "postgres/sql/02_chats/03_messengers_tg_max.sql"
pytestmark = pytest.mark.skipif(not DSN, reason="CHATS_TEST_POSTGRES_DSN not set")


async def isolated(test):
    schema = "test_chat_title_" + uuid4().hex
    admin = await asyncpg.connect(DSN)
    pool = None
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4,
                                         server_settings={"search_path": schema})
        await test(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


@pytest.mark.parametrize("db_cls,provider", [(TelegramDB, "telegram"), (MaxDB, "max")])
def test_chat_title_roundtrip(db_cls, provider):
    async def scenario(pool):
        sql = SQL_PATH.read_text()
        async with pool.acquire() as conn:
            await conn.execute(sql)
            await conn.execute(sql)  # повторный прогон не падает
            # старая БД без колонки: её добавляет _ensure_schema на старте
            await conn.execute(f"ALTER TABLE {provider}_chat_settings DROP COLUMN chat_title")
        db = db_cls(pool)
        await db.init_db_pool()
        await db.upsert_chat("-1001", 56)

        s = await db.update_settings("-1001", chat_title="Отдел аудита", agent_name="")
        assert s["chat_title"] == "Отдел аудита" and s["agent_name"] == ""
        [row] = await db.list_chats_with_settings(user_id=56)
        assert row["settings"]["chat_title"] == "Отдел аудита"
        assert row["settings"]["agent_name"] == ""

        # другие поля не затирают название, пустая строка — очищает
        await db.update_settings("-1001", agent_model="gemini")
        assert (await db.get_settings("-1001"))["chat_title"] == "Отдел аудита"
        await db.update_settings("-1001", chat_title="")
        assert (await db.get_settings("-1001"))["chat_title"] == ""

    asyncio.run(isolated(scenario))
