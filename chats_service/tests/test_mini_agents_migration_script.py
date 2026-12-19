"""Регрессия автономной миграции: синхронизация SQL, пул, атомарность и CLI."""
import asyncio
import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'chats_service/scripts/migrate_mini_agents.py'


def load_runner():
    spec = importlib.util.spec_from_file_location('mini_agent_migration_runner', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_pool(*, missing=False, invalid=False):
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetchval = AsyncMock(return_value=None if missing else 'existing_table')
    conn.fetchrow = AsyncMock(side_effect=[
        {'database': 'test_db', 'role': 'test_owner', 'schema': 'test_schema'},
        {'total': 4, 'assigned': 2, 'missing': int(invalid), 'non_web': 0},
    ])
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock()
    transaction.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = transaction
    acquisition = MagicMock()
    acquisition.__aenter__ = AsyncMock(return_value=conn)
    acquisition.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acquisition
    pool.close = AsyncMock()
    return pool, conn, transaction, acquisition


def test_standalone_sql_matches_canonical_postgres_migration():
    runner = load_runner()
    sql = (ROOT / 'postgres/sql/02_chats/09_chat_mini_agents.sql').read_text(encoding='utf-8').strip()
    assert sql.startswith('BEGIN;') and sql.endswith('COMMIT;')
    assert runner.MIGRATION_SQL.strip() == sql[len('BEGIN;'):-len('COMMIT;')].strip()


@pytest.mark.parametrize('module_launch', [False, True])
def test_help_works_without_importing_service_or_opening_pool(tmp_path, module_launch):
    import os
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    for key in ('DB_HOST', 'DB_PORT', 'DB_USER', 'DB_PASSWORD', 'DB_NAME'):
        env.pop(key, None)
    args = ['-m', 'scripts.migrate_mini_agents'] if module_launch else [str(SCRIPT)]
    cwd = ROOT / 'chats_service' if module_launch else tmp_path
    result = subprocess.run([sys.executable, *args, '--help'], cwd=cwd,
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    assert 'PYTHONPATH=/app' in result.stdout
    assert not result.stderr


def test_apply_migration_checks_and_commits_through_given_pool():
    runner = load_runner()
    pool, conn, tx, acquired = fixture_pool()
    result = asyncio.run(runner.apply_migration(pool))
    assert result['missing'] == 0 and result['assigned'] == 2
    assert any(call.args == (runner.MIGRATION_SQL,) for call in conn.execute.call_args_list)
    tx.__aexit__.assert_awaited_once_with(None, None, None)
    acquired.__aexit__.assert_awaited_once_with(None, None, None)


@pytest.mark.parametrize('kind', ['missing_tables', 'invalid_result'])
def test_migration_failure_exits_transaction_and_releases_connection(kind):
    runner = load_runner()
    pool, conn, tx, acquired = fixture_pool(missing=kind == 'missing_tables', invalid=kind == 'invalid_result')
    with pytest.raises(RuntimeError):
        asyncio.run(runner.apply_migration(pool))
    assert tx.__aexit__.await_args.args[0] is RuntimeError
    assert acquired.__aexit__.await_args.args[0] is RuntimeError
    if kind == 'missing_tables':
        assert not any(call.args == (runner.MIGRATION_SQL,) for call in conn.execute.call_args_list)


@pytest.mark.parametrize('fails', [False, True])
def test_run_uses_standard_service_initializer_and_always_closes_pool(monkeypatch, fails):
    import app.db.chats_tables as tables
    runner = load_runner()
    pool, _, _, _ = fixture_pool()
    class DB:
        async def init_db_pool(self):
            self.pool = pool
    monkeypatch.setattr(tables, 'DataBaseChats', DB)
    runner.apply_migration = AsyncMock(side_effect=RuntimeError('test rollback') if fails else None,
                                     return_value={'assigned': 2})
    if fails:
        with pytest.raises(RuntimeError, match='test rollback'):
            asyncio.run(runner.run())
    else:
        assert asyncio.run(runner.run()) == {'assigned': 2}
    runner.apply_migration.assert_awaited_once_with(pool)
    pool.close.assert_awaited_once_with()
