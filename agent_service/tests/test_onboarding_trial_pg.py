"""Real PostgreSQL: migration and atomic trial admissions (explicit test DSN only).

TRIAL_TEST_PG_DSN points to a disposable PG instance; each test creates/drops
its own database, never changes tables in the supplied database.
"""
import asyncio
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from agent.core import llm_key_gate as gate

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = (ROOT / "postgres/sql/01_auth/05_onboarding_llm_trial.sql").read_text()
BASE_SCHEMA = (ROOT / "postgres/sql/01_auth/01_users_and_profile.sql").read_text()
DSN = os.getenv("TRIAL_TEST_PG_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="TRIAL_TEST_PG_DSN not set")


def run_pg(body):
    async def run():
        admin = await asyncpg.connect(DSN)
        name = "test_trial_" + uuid.uuid4().hex
        pool = None
        try:
            await admin.execute(f'CREATE DATABASE "{name}"')
            pool = await asyncpg.create_pool(DSN, database=name, min_size=1, max_size=12)
            await pool.execute(BASE_SCHEMA)
            await body(pool)
        finally:
            if pool:
                await pool.close()
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
            await admin.close()
    asyncio.run(run())


async def user(pool, name):
    return await pool.fetchval(
        "INSERT INTO users (username, password_hash) VALUES ($1, 'test') RETURNING id", name)


def trial_env(monkeypatch, n="3"):
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_KEY", "1")
    monkeypatch.setenv("ONBOARDING_SHARED_LLM_REQUESTS", n)
    monkeypatch.setenv("REQUIRE_USER_LLM_KEY", "1")
    monkeypatch.setattr(gate, "resolve_cloud_llm_key", AsyncMock(return_value=None))
    monkeypatch.setattr(gate, "_model_needs_user_key", lambda *a: True)


async def admit(pool, uid):
    return await gate.check_llm_key(SimpleNamespace(pool=pool), user_id=uid, agent_model="coder")


def test_migration_eligibility_snapshot_and_tour_completion(monkeypatch):
    trial_env(monkeypatch)
    async def body(pool):
        old = await user(pool, "old")
        pending = await user(pool, "pending")
        absent = await user(pool, "absent")
        await pool.execute("INSERT INTO user_onboarding (user_id,demo_seen) VALUES ($1,true),($2,false)", old, pending)
        await pool.execute(MIGRATION)
        assert (await admit(pool, old)).blocked
        # Complete/skip the tour BEFORE the first query. All N requests still available.
        await pool.execute("UPDATE user_onboarding SET demo_seen=true WHERE user_id=$1", pending)
        assert not (await admit(pool, pending)).blocked
        assert not (await admit(pool, absent)).blocked
        # Rerun after changing flags must not grant an existing ineligible account a trial.
        await pool.execute("UPDATE user_onboarding SET demo_seen=false WHERE user_id=$1", old)
        await pool.execute(MIGRATION)
        assert (await admit(pool, old)).blocked
        assert await pool.fetchval("SELECT onboarding_llm_requests_used FROM users WHERE id=$1", pending) == 1
    run_pg(body)


def test_new_account_three_queries_after_tour_then_stub_and_restart(monkeypatch):
    trial_env(monkeypatch)
    async def body(pool):
        await pool.execute(MIGRATION)
        uid = await user(pool, "new")
        await pool.execute("INSERT INTO user_onboarding (user_id,demo_seen) VALUES ($1,true)", uid)
        for _ in range(3):
            g = await admit(pool, uid)
            assert not g.blocked and g.reason == "onboarding" and g.key is None
        assert (await admit(pool, uid)).message == gate.NO_LLM_KEY_MSG_WEB
        # New connection / idempotent migration / deleting onboarding state cannot reset usage.
        await pool.execute("DELETE FROM user_onboarding WHERE user_id=$1", uid)
        await pool.execute(MIGRATION)
        async with pool.acquire() as conn:
            assert not await gate.claim_onboarding_request(conn, uid)
        assert await pool.fetchval("SELECT onboarding_llm_requests_used FROM users WHERE id=$1", uid) == 3
    run_pg(body)


def test_parallel_requests_never_exceed_n(monkeypatch):
    trial_env(monkeypatch, "5")
    async def body(pool):
        await pool.execute(MIGRATION)
        uid = await user(pool, "parallel")
        results = await asyncio.gather(*(admit(pool, uid) for _ in range(40)))
        assert sum(not g.blocked for g in results) == 5
        assert sum(g.blocked for g in results) == 35
        assert await pool.fetchval("SELECT onboarding_llm_requests_used FROM users WHERE id=$1", uid) == 5
    run_pg(body)


def test_limit_change_does_not_reset_and_unknown_user_cannot_claim(monkeypatch):
    trial_env(monkeypatch, "2")
    async def body(pool):
        await pool.execute(MIGRATION)
        uid = await user(pool, "limits")
        assert not (await admit(pool, uid)).blocked
        assert not (await admit(pool, uid)).blocked
        assert (await admit(pool, uid)).blocked
        monkeypatch.setenv("ONBOARDING_SHARED_LLM_REQUESTS", "4")
        assert not (await admit(pool, uid)).blocked
        assert not (await admit(pool, uid)).blocked
        assert (await admit(pool, uid)).blocked
        assert (await admit(pool, 999999)).blocked
        monkeypatch.setenv("ONBOARDING_SHARED_LLM_REQUESTS", "1")
        assert (await admit(pool, uid)).blocked
    run_pg(body)


def test_missing_migration_fails_closed(monkeypatch):
    trial_env(monkeypatch)
    async def body(pool):
        uid = await user(pool, "no_migration")
        assert (await admit(pool, uid)).blocked
    run_pg(body)


def test_live_migration_matches_sql():
    import ast
    mod = ast.parse((ROOT / "auth_service/onboarding_llm.py").read_text())
    ddl = next(ast.literal_eval(n.value) for n in mod.body if isinstance(n, ast.Assign))
    assert ddl.strip() == MIGRATION.strip()
