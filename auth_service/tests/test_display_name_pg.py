"""DataBaseUser.set_display_name на настоящем Postgres (PG_TEST_DSN, иначе skip)."""
import asyncio
import os

import pytest

asyncpg = pytest.importorskip("asyncpg")
DSN = os.getenv("PG_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="PG_TEST_DSN не задан")


def _run(body):
    async def main():
        import users_tables
        import display_name as dn
        db = users_tables.RealDataBaseUser()
        db.pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await db.pool.execute("""DROP TABLE IF EXISTS users;
                CREATE TABLE users (id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                    password_hash TEXT, source TEXT, is_guest BOOLEAN DEFAULT FALSE)""")
            # DDL дважды: на живой базе он идёт при каждом старте
            await db.pool.execute(dn.DISPLAY_NAME_DDL)
            await db.pool.execute(dn.DISPLAY_NAME_DDL)
            await db.pool.execute("INSERT INTO users (username) VALUES ('ivkrutalev-2144316'), ('ChUvAcHoK'), ('pavel')")
            await body(db)
        finally:
            await db.pool.execute("DROP TABLE IF EXISTS users")
            await db.pool.close()
    asyncio.run(main())


def test_set_get_reset():
    async def body(db):
        assert await db.get_display_name(2) is None
        r = await db.set_display_name(2, "  Чувачок  ")
        assert r == {"display_name": "Чувачок", "username": "ChUvAcHoK"}
        assert await db.get_display_name(2) == "Чувачок"
        # логин не тронут
        assert await db.pool.fetchval("SELECT username FROM users WHERE id = 2") == "ChUvAcHoK"
        assert (await db.set_display_name(2, ""))["display_name"] is None
        assert await db.get_display_name(2) is None
        # ник, равный своему логину, хранить незачем
        assert (await db.set_display_name(2, "ChUvAcHoK"))["display_name"] is None
    _run(body)


def test_taken_by_nick_or_login_case_insensitive():
    async def body(db):
        await db.set_display_name(1, "Илья")
        with pytest.raises(LookupError, match="taken"):
            await db.set_display_name(2, "илья")
        with pytest.raises(LookupError, match="taken"):
            await db.set_display_name(2, "PAVEL")       # чужой логин
        await db.set_display_name(1, "ИЛЬЯ")            # свой ник в другом регистре можно
        assert await db.get_display_name(1) == "ИЛЬЯ"
    _run(body)


def test_unique_index_holds_under_race():
    async def body(db):
        res = await asyncio.gather(db.set_display_name(1, "Гонка"), db.set_display_name(2, "гонка"),
                                   return_exceptions=True)
        assert sorted(type(x).__name__ for x in res) == ["LookupError", "dict"]
        assert await db.pool.fetchval("SELECT count(*) FROM users WHERE lower(display_name) = 'гонка'") == 1
    _run(body)


def test_unknown_user():
    async def body(db):
        with pytest.raises(LookupError, match="not found"):
            await db.set_display_name(999, "Кто-то")
    _run(body)
