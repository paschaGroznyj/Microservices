"""snowmen: POST /snowmen пишет строку в snow.snowmen; DDL модуля совпадает с SQL-файлом.

Роутер — на фейковом пуле. SQL — на реальном PostgreSQL в транзакции с откатом:
  CHATS_TEST_POSTGRES_DSN=postgresql://... pytest tests/test_snowmen.py
"""
import asyncio
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import snowmen

DSN = os.getenv("CHATS_TEST_POSTGRES_DSN")
SQL_PATH = Path(__file__).resolve().parents[2] / "postgres/sql/02_chats/10_snowmen.sql"


class FakePool:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def execute(self, sql, *args):
        if self.fail:
            raise RuntimeError("db down")
        self.calls.append((sql, args))


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(snowmen.router)
    yield TestClient(app)
    snowmen.bind(None)


def test_post_inserts_one_row(client):
    pool = FakePool()
    snowmen.bind(pool)
    r = client.post("/snowmen", json={"user_id": 56})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert pool.calls == [(snowmen.INSERT, (56,))]


@pytest.mark.parametrize("body", [{}, {"user_id": 0}, {"user_id": -3}, {"user_id": "x"}])
def test_post_rejects_bad_user(client, body):
    pool = FakePool()
    snowmen.bind(pool)
    assert client.post("/snowmen", json=body).status_code == 422
    assert pool.calls == []


def test_post_without_pool_is_503(client):
    snowmen.bind(None)
    assert client.post("/snowmen", json={"user_id": 56}).status_code == 503


def test_post_db_error_is_500(client):
    snowmen.bind(FakePool(fail=True))
    r = client.post("/snowmen", json={"user_id": 56})
    assert r.status_code == 500 and r.json()["detail"] == "snowman not saved"


def _statements(sql: str) -> list[str]:
    sql = re.sub(r"--[^\n]*", "", sql)
    return [" ".join(s.split()) for s in sql.split(";") if s.strip()]


def test_module_ddl_matches_sql_file():
    assert _statements(snowmen.DDL) == _statements(SQL_PATH.read_text())


@pytest.mark.skipif(not DSN, reason="CHATS_TEST_POSTGRES_DSN not set")
def test_rows_count_snowmen_postgres():
    import asyncpg

    async def run():
        conn = await asyncpg.connect(DSN)
        tr = conn.transaction()
        await tr.start()
        try:
            if not await conn.fetchval("SELECT to_regclass('public.users') IS NOT NULL"):
                await conn.execute("CREATE TABLE public.users (id SERIAL PRIMARY KEY,"
                                   " username TEXT NOT NULL, password_hash TEXT NOT NULL)")
            await conn.execute(SQL_PATH.read_text())
            await conn.execute(snowmen.DDL)  # повторный прогон на живой схеме не падает
            add_user = "INSERT INTO public.users (username, password_hash) VALUES ($1, 'x') RETURNING id"
            a = await conn.fetchval(add_user, "snow_a_" + uuid4().hex[:8])
            b = await conn.fetchval(add_user, "snow_b_" + uuid4().hex[:8])
            for uid in (a, a, a, b):
                await conn.execute(snowmen.INSERT, uid)
            rows = await conn.fetch("SELECT user_id, count(*) AS n, bool_and(created_at > now() - interval '1 minute') AS fresh"
                                    " FROM snow.snowmen WHERE user_id = ANY($1::int[]) GROUP BY user_id", [a, b])
            assert {r["user_id"]: r["n"] for r in rows} == {a: 3, b: 1}
            assert all(r["fresh"] for r in rows)
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                async with conn.transaction():
                    await conn.execute(snowmen.INSERT, 2_000_000_000)
            await conn.execute("DELETE FROM public.users WHERE id = $1", a)
            assert await conn.fetchval("SELECT count(*) FROM snow.snowmen WHERE user_id = $1", a) == 0
        finally:
            await tr.rollback()
            await conn.close()

    asyncio.run(run())
