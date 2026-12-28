"""DataBaseUser.change_password на настоящем Postgres (PG_TEST_DSN, иначе skip)."""
import asyncio
import os

import pytest

asyncpg = pytest.importorskip("asyncpg")
DSN = os.getenv("PG_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="PG_TEST_DSN не задан")


def _run(body):
    async def main():
        import users_tables
        db = users_tables.RealDataBaseUser()  # conftest подменяет DataBaseUser заглушкой
        db.pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await db.pool.execute("""DROP TABLE IF EXISTS users;
                CREATE TABLE users (id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                    password_hash TEXT, source TEXT, is_guest BOOLEAN DEFAULT FALSE)""")
            await body(db)
        finally:
            await db.pool.execute("DROP TABLE IF EXISTS users")
            await db.pool.close()
    asyncio.run(main())


def test_authentik_account_sets_password_and_keeps_sso():
    async def body(db):
        uid = await db.add_user("ivanov-1234567", external=True, source="authentik")
        assert await db.get_password_kind_by_id(uid) == ("ivanov-1234567", "external")
        # по текущему паролю (без SSO) задать нельзя
        assert await db.change_password(uid, "anything", "newpass2") == "external"
        assert await db.change_password(uid, None, "newpass2") == "ok"
        assert (await db.get_password_kind_by_id(uid))[1] == "password"
        assert await db.get_login_kind("ivanov-1234567") == "password"
        assert (await db.check_user_password("ivanov-1234567", "newpass2", back_user_id=True))["id"] == uid
        h = await db.pool.fetchval("SELECT password_hash FROM users WHERE id=$1", uid)
        # повторный вход через Authentik не затирает заданный пароль
        assert await db.add_user("ivanov-1234567", external=True, source="authentik") == uid
        assert await db.pool.fetchval("SELECT password_hash FROM users WHERE id=$1", uid) == h
    _run(body)


def test_sso_change_and_same_password():
    async def body(db):
        uid = await db.add_user("petrov-1", "oldpass1")
        assert await db.change_password(uid, None, "oldpass1") == "same_password"
        assert await db.change_password(uid, None, "newpass2") == "ok"
        assert await db.change_password(uid, "oldpass1", "x-pass-3") == "wrong_password"
        assert await db.change_password(uid, "newpass2", "x-pass-3") == "ok"
        assert await db.check_user_password("petrov-1", "x-pass-3")
    _run(body)


def test_repeat_login_does_not_burn_sequence():
    """Повторные входы через Authentik и регистрация на занятый ник не сдвигают users_id_seq."""
    async def body(db):
        a = await db.add_user("sidorov-1", external=True, source="authentik")
        for _ in range(5):
            assert await db.add_user("sidorov-1", external=True, source="authentik") == a
        assert await db.add_user("sidorov-1", "somepass1") is None
        b = await db.add_user("kuznetsov-2", external=True, source="authentik")
        assert b == a + 1
    _run(body)
