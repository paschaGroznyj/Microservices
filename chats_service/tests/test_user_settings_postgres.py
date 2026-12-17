"""user_settings: запись, чтение и мост из Redis-очереди (реальный PostgreSQL).

Регрессия 17.12: _normalize_setting_model потерял @staticmethod, вызов
self._normalize_setting_model(x) падал TypeError — настройки не писались
в таблицу, GET /user/settings отдавал дефолты.

Запуск: CHATS_TEST_POSTGRES_DSN=postgresql://... pytest tests/test_user_settings_postgres.py
"""
import asyncio
import os
import re
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest

from app.db.chats_tables import DataBaseChats

DSN = os.getenv("CHATS_TEST_POSTGRES_DSN")
SQL_PATH = Path(__file__).resolve().parents[2] / "postgres/sql/02_chats/01_chats_core.sql"
pytestmark = pytest.mark.skipif(not DSN, reason="CHATS_TEST_POSTGRES_DSN not set")


def _user_settings_ddl() -> str:
    sql = SQL_PATH.read_text()
    m = re.search(r"CREATE TABLE IF NOT EXISTS user_settings \(.*?\);", sql, re.S)
    alters = re.findall(r"ALTER TABLE user_settings [^;]*;", sql)
    return m.group(0) + "\n" + "\n".join(alters)


async def isolated(test):
    schema = "test_user_settings_" + uuid4().hex
    admin = await asyncpg.connect(DSN)
    pool = None
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        pool = await asyncpg.create_pool(
            DSN, min_size=1, max_size=4,
            server_settings={"search_path": schema},
        )
        async with pool.acquire() as conn:
            await conn.execute(_user_settings_ddl())
        db = DataBaseChats.__new__(DataBaseChats)
        db.pool = pool
        await test(db)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


def test_normalizers_callable_on_instance():
    db = DataBaseChats.__new__(DataBaseChats)
    assert db._normalize_setting_model("designer") == "claude"
    assert db._normalize_setting_model(None) == "gpt"
    assert db._normalize_reasoning_level("XHigh") == "xhigh"
    assert db._normalize_reasoning_level("auto") is None


def test_user_settings_roundtrip():
    async def scenario(db):
        uid = 56
        saved = await db.upsert_user_settings(
            uid, selected_model="deepseek", reasoning_level="xhigh",
            has_reasoning_level=True, selected_tools=["search_internet"],
        )
        assert saved["selected_model"] == "deepseek"
        assert saved["reasoning_level"] == "xhigh"

        got = await db.get_user_settings(uid)  # то, что отдаётся после F5
        assert got["selected_model"] == "deepseek"
        assert got["reasoning_level"] == "xhigh"
        assert got["selected_tools"] == ["search_internet"]

        # смена модели без уровня не затирает уровень
        await db.upsert_user_settings(uid, selected_model="designer")
        got = await db.get_user_settings(uid)
        assert got["selected_model"] == "claude" and got["reasoning_level"] == "xhigh"

        # явный сброс уровня -> NULL (дефолт YAML)
        await db.upsert_user_settings(uid, reasoning_level=None, has_reasoning_level=True)
        assert (await db.get_user_settings(uid))["reasoning_level"] is None

        # мусорный уровень не пишется
        await db.upsert_user_settings(uid, reasoning_level="medium-ish", has_reasoning_level=True)
        assert (await db.get_user_settings(uid))["reasoning_level"] is None

    asyncio.run(isolated(scenario))
