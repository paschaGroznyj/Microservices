import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'
import asyncio
import re
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest

from app.db.chats_tables import DataBaseChats
from app.core.mini_agents import MINI_AGENT_TYPES

DSN = os.getenv('CHATS_TEST_POSTGRES_DSN')
ROOT = Path(__file__).resolve().parents[2]
SQL_FILE = os.getenv('MINI_AGENTS_TEST_SQL_FILE')
sql_path = Path(SQL_FILE) if SQL_FILE is not None else ROOT / 'postgres/sql/02_chats/09_chat_mini_agents.sql'
if not sql_path.is_absolute():
    raise ValueError('MINI_AGENTS_TEST_SQL_FILE must be an absolute path')
if not sql_path.is_file():
    raise ValueError(f'Mini-agent migration SQL file does not exist: {sql_path}')
MANUAL_SQL = sql_path.read_text(encoding='utf-8')
if not MANUAL_SQL.strip():
    raise ValueError(f'Mini-agent migration SQL file is empty: {sql_path}')
pytestmark = pytest.mark.skipif(
    not DSN,
    reason='CHATS_TEST_POSTGRES_DSN must be set',
)


async def isolated(scenario):
    schema = 'test_mini_agent_' + uuid4().hex
    admin = await asyncpg.connect(DSN)
    pool = None
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6,
                                         server_settings={'search_path': schema})
        async with pool.acquire() as conn:
            await conn.execute((ROOT / 'postgres/sql/02_chats/01_chats_core.sql').read_text())
            await conn.execute((ROOT / 'postgres/sql/02_chats/04_agent_tasks.sql').read_text())
            await conn.execute('CREATE TABLE users (id BIGINT PRIMARY KEY, username TEXT UNIQUE)')
            await conn.execute("INSERT INTO users VALUES (7, 'owner'), (8, 'other')")
            await conn.execute((ROOT / 'postgres/sql/03_agent/03_chats_forks.sql').read_text())
        db = DataBaseChats()
        db.pool = pool
        await scenario(db, pool)
    finally:
        if pool:
            await pool.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


def identity(row):
    assert row['mini_agent_type'] in MINI_AGENT_TYPES
    assert re.fullmatch(r'[A-Za-z][A-Za-z0-9]{0,31}', row['mini_agent_name'])
    return row['mini_agent_type'], row['mini_agent_name']


def test_manual_migration_backfills_once_and_skips_bot():
    async def scenario(db, pool):
        await pool.execute("""
            INSERT INTO chats(user_id, chat_id, message_text) VALUES
                (7, 'legacy', 'needle legacy'), (-1, 'bot-only', 'bot');
            INSERT INTO chat_sidebar_meta(chat_id, user_id, auto_title) VALUES ('legacy', -1, 'Auto title');
            INSERT INTO chat_types_agent(chat_id, user_id) VALUES ('empty-legacy', 7);
        """)
        sql = MANUAL_SQL
        await pool.execute(sql)
        before = await pool.fetch('SELECT * FROM chat_sidebar_meta ORDER BY chat_id, user_id')
        owner = next(row for row in before if row['chat_id'] == 'legacy' and row['user_id'] == 7)
        identity(owner)
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id = 'bot-only'")
        bot = next(row for row in before if row['user_id'] == -1)
        assert bot['mini_agent_type'] is None and bot['mini_agent_name'] is None
        await pool.execute(sql)
        async with pool.acquire() as conn:
            await db._DataBaseChats__init_db(conn)
        assert before == await pool.fetch('SELECT * FROM chat_sidebar_meta ORDER BY chat_id, user_id')
        await db.ensure_sidebar_meta_for_user('owner')
        assert identity(await db.get_chat_mini_agent('legacy', 7)) == identity(owner)
        await db.set_chat_auto_title('legacy', -1, 'Do not overwrite')
        assert await pool.fetchval("SELECT auto_title FROM chat_sidebar_meta WHERE chat_id='legacy' AND user_id=-1") == 'Auto title'
        assert await pool.fetchval("SELECT mini_agent_name FROM chat_sidebar_meta WHERE chat_id='legacy' AND user_id=-1") is None
    asyncio.run(isolated(scenario))


def test_allocate_persist_serialize_owner_checks_and_partial_updates():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        initial = await db.allocate_chat('allocated', 7, 'research')
        original = identity(initial)
        assert await db.get_chat_type('allocated', 7) == 'research'
        single = await db.get_chat_messages('allocated', 'owner')
        assert identity(single) == original
        assert single['messages'] == []
        assert original == identity(await db.get_chat_mini_agent('allocated', 7))
        assert identity((await db.get_user_chats_summary('owner'))[0]) == original
        assert identity((await db.get_user_chats_page('owner'))['chats'][0]) == original
        assert await db.update_chat_mini_agent('allocated', 8, 'pink') is None
        assert not await db.rename_chat('allocated', 8, 'Stolen')
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id='allocated' AND user_id=8")
        assert await db.update_chat_mini_agent('missing', 7, 'pink') is None
        updated = await db.update_chat_mini_agent('allocated', 7, mini_agent_name='ZyraNova')
        assert updated['mini_agent_type'] == original[0]
        updated = await db.update_chat_mini_agent('allocated', 7, mini_agent_type='teal')
        assert updated['mini_agent_name'] == 'ZyraNova'
        await asyncio.gather(
            db.update_chat_mini_agent('allocated', 7, mini_agent_type='green'),
            db.update_chat_mini_agent('allocated', 7, mini_agent_name='AetherXii'),
        )
        assert identity(await db.get_chat_mini_agent('allocated', 7)) == ('green', 'AetherXii')
        assert await db.rename_chat('allocated', 7, 'Manual title')
        await pool.execute("INSERT INTO chats(user_id,chat_id,message_text) VALUES (7,'allocated','needle text')")
        await db.set_chat_auto_title('allocated', -1, 'Auto title')
        assert identity((await db.search_user_messages('owner', 'needle'))[0]) == ('green', 'AetherXii')
        await db.allocate_chat('newer', 7)
        page = await db.get_user_chats_page('owner', limit=1, include='allocated')
        assert len(page['chats']) == 2
        assert identity(next(row for row in page['chats'] if row['id'] == 'allocated')) == ('green', 'AetherXii')
        next_page = await db.get_user_chats_page('owner', limit=1, cursor=page['next_cursor'])
        assert identity(next_page['chats'][0]) == ('green', 'AetherXii')
        assert identity(await db.get_chat_mini_agent('allocated', 7)) == ('green', 'AetherXii')
        await db.mark_chat_deleted('allocated', 7)
        assert await db.update_chat_mini_agent('allocated', 7, 'purple') is None
        assert await db.get_chat_mini_agent('allocated', 7) is None
        assert not await db.rename_chat('allocated', 7, 'Undelete')
        assert all(row['id'] != 'allocated' for row in await db.get_user_chats_summary('owner'))
    asyncio.run(isolated(scenario))


def test_old_owner_can_update_and_fork_inherits_identity():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await pool.execute("""
            CREATE TABLE agent_journal (
                id BIGSERIAL PRIMARY KEY, chat_id TEXT, entry_type TEXT, content TEXT, context JSONB,
                user_id BIGINT, is_archived BOOLEAN, archive_summary TEXT,
                created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ);
            CREATE TABLE chat_rolling_summary (
                chat_id TEXT PRIMARY KEY, summary_text TEXT, covers_messages INT,
                covered_up_to_id INT, updated_at TIMESTAMPTZ);
            INSERT INTO chats (user_id, chat_id, message_text, is_from_bot, message_id)
                VALUES (7,'parent','needle',FALSE,'user'),(-1,'parent','answer',TRUE,'point');
        """)
        parent = await db.update_chat_mini_agent('parent', 7, 'mint', 'ParentOwner')
        assert identity(parent) == ('mint', 'ParentOwner')
        assert await db.rename_chat('parent', 7, 'Parent title')
        fork = await db.fork_chat('parent', 'point', 'child', 7)
        assert identity(fork) == ('mint', 'ParentOwner')
        assert fork['auto_title'] == 'Parent title (1)'
        assert identity(fork) == identity(await db.get_chat_mini_agent('child', 7))
        assert identity(await db.get_chat_mini_agent('parent', 7)) == ('mint', 'ParentOwner')
        assert identity(next(row for row in await db.get_user_chats_summary('owner') if row['id']=='child')) == identity(fork)
    asyncio.run(isolated(scenario))


@pytest.mark.parametrize('field,value', [
    ('mini_agent_type', 'red'), ('mini_agent_type', None), ('mini_agent_name', ''),
    ('mini_agent_name', 'Two Words'), ('mini_agent_name', 'Élon'),
    ('mini_agent_name', 'A' * 33), ('mini_agent_name', 'Elon\n'),
])
def test_database_rejects_invalid_identity(field, value):
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await db.allocate_chat('owned', 7)
        with pytest.raises(asyncpg.CheckViolationError):
            await pool.execute(f'UPDATE chat_sidebar_meta SET {field}=$1 WHERE chat_id=$2', value, 'owned')
    asyncio.run(isolated(scenario))


def test_http_routes_persist_and_return_real_postgres_identity(monkeypatch):
    import importlib
    from unittest.mock import AsyncMock, MagicMock

    import httpx

    monkeypatch.setattr('kafka.KafkaProducer', MagicMock())
    module = importlib.import_module('app.app')
    monkeypatch.setattr(module, '_flush_pending_reactions_from_redis', AsyncMock())

    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        monkeypatch.setattr(module, 'db', db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app),
                                     base_url='http://test') as client:
            response = await client.post('/chat/new', json={'user_id': 7, 'type_agent': 'research', 'gateway_target': 'main'})
            assert response.status_code == 200
            created = response.json()
            identity(created)
            chat_id = created['chat_id']
            response = await client.post('/chat/mini-agent', json={
                'chat_id': chat_id, 'user_id': 7,
                'mini_agent_type': 'purple', 'mini_agent_name': 'ExaAeon',
            })
            assert response.status_code == 200
            canonical = ('purple', 'ExaAeon')
            assert identity(response.json()) == canonical
            headers = {'X-User-Name': 'owner'}
            response = await client.get('/user/chats', headers=headers)
            assert response.status_code == 200
            assert identity(response.json()['chats'][0]) == canonical
            response = await client.get('/user/chats/page', headers=headers)
            assert response.status_code == 200
            assert identity(response.json()['chats'][0]) == canonical
            response = await client.get(f'/chat/{chat_id}/messages', headers=headers)
            assert response.status_code == 200
            assert identity(response.json()) == canonical
            await pool.execute('INSERT INTO chats(user_id,chat_id,message_text) VALUES (7,$1,$2)',
                               chat_id, 'needle from HTTP')
            response = await client.get('/user/messages/search', params={'q': 'needle'}, headers=headers)
            assert response.status_code == 200
            assert identity(response.json()['results'][0]) == canonical
            response = await client.post('/chat/rename', json={
                'chat_id': chat_id, 'user_id': 7, 'new_title': 'T' * 200,
            })
            assert response.status_code == 200
            response = await client.post('/chat/mini-agent', json={
                'chat_id': chat_id, 'user_id': 8, 'mini_agent_name': 'Intruder',
            })
            assert response.status_code == 404
            assert identity(await db.get_chat_mini_agent(chat_id, 7)) == canonical
            await db.mark_chat_deleted(chat_id, 7)
            response = await client.post('/chat/mini-agent', json={
                'chat_id': chat_id, 'user_id': 7, 'mini_agent_name': 'Undelete',
            })
            assert response.status_code == 404

    asyncio.run(isolated(scenario))


@pytest.mark.parametrize('chat_id,user_id', [
    ('missing', 7), ('foreign', 7), ('poisoned', 7), ('bot-only', -1),
])
def test_favorite_and_delete_cannot_manufacture_ownership(chat_id, user_id):
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await db.allocate_chat('foreign', 8)
        await pool.execute("""
            INSERT INTO chats(user_id,chat_id,message_text,is_from_bot) VALUES
                (-1,'bot-only','answer',TRUE);
            INSERT INTO chat_sidebar_meta(chat_id,user_id,is_favorite,renamed_title)
                VALUES ('poisoned',7,TRUE,'Legacy arbitrary favorite');
            INSERT INTO user_settings(user_id,active_chat_id) VALUES (7,'foreign');
        """)
        before = await pool.fetch('SELECT * FROM chat_sidebar_meta ORDER BY chat_id,user_id')
        assert not await db.set_chat_favorite(chat_id, user_id, True)
        assert not await db.mark_chat_deleted(chat_id, user_id)
        assert not await db.rename_chat(chat_id, user_id, 'Stolen')
        assert await db.update_chat_mini_agent(chat_id, user_id, mini_agent_name='Stolen') is None
        assert await db.get_chat_mini_agent(chat_id, user_id) is None
        assert before == await pool.fetch('SELECT * FROM chat_sidebar_meta ORDER BY chat_id,user_id')
        assert await pool.fetchval('SELECT active_chat_id FROM user_settings WHERE user_id=7') == 'foreign'
        assert await db.get_user_chats_summary('owner') == []
    asyncio.run(isolated(scenario))


def test_favorite_then_delete_allocated_chat_preserves_identity_and_clears_active():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        original = identity(await db.allocate_chat('owned', 7))
        await pool.execute("INSERT INTO user_settings(user_id,active_chat_id) VALUES (7,'owned')")
        assert await db.set_chat_favorite('owned', 7, True)
        assert (await db.get_user_chats_page('owner'))['chats'][0]['is_favorite']
        assert await db.set_chat_favorite('owned', 7, False)
        assert identity(await db.get_chat_mini_agent('owned', 7)) == original
        assert await db.mark_chat_deleted('owned', 7)
        assert await pool.fetchval('SELECT active_chat_id FROM user_settings WHERE user_id=7') is None
        before = await pool.fetchrow("SELECT * FROM chat_sidebar_meta WHERE chat_id='owned'")
        assert not await db.set_chat_favorite('owned', 7, True)
        assert not await db.mark_chat_deleted('owned', 7)
        assert not await db.rename_chat('owned', 7, 'Undelete')
        assert await db.update_chat_mini_agent('owned', 7, mini_agent_name='Undelete') is None
        assert before == await pool.fetchrow("SELECT * FROM chat_sidebar_meta WHERE chat_id='owned'")
    asyncio.run(isolated(scenario))


@pytest.mark.parametrize('limit', [1, 2, 3])
def test_metadata_only_pagination_ties_use_chat_id_without_skips(limit):
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        for chat_id in ['tie-a', 'tie-b', 'tie-c', 'tie-d', 'tie-e', 'tie-f', 'favorite']:
            await db.allocate_chat(chat_id, 7)
        await pool.execute("UPDATE chat_sidebar_meta SET created_at='2026-01-01T00:00:00Z'")
        assert await db.set_chat_favorite('favorite', 7, True)
        seen = []
        cursor = None
        for _ in range(10):
            page = await db.get_user_chats_page('owner', limit=limit, cursor=cursor)
            if cursor is None:
                assert page['total'] == 7
                assert page['chats'][0]['id'] == 'favorite'
            else:
                assert all(not row['is_favorite'] for row in page['chats'])
            seen.extend(row['id'] for row in page['chats'] if not row['is_favorite'])
            if not page['has_more']:
                assert page['next_cursor'] is None
                break
            cursor = page['next_cursor']
            assert len(db.parse_chats_cursor(cursor)) == 3
        assert seen == ['tie-f', 'tie-e', 'tie-d', 'tie-c', 'tie-b', 'tie-a']
        assert len(set(seen)) == len(seen)
        page = await db.get_user_chats_page('owner', limit=1, include='tie-a')
        assert [row['id'] for row in page['chats']] == ['favorite', 'tie-f', 'tie-a']
        following = await db.get_user_chats_page('owner', limit=1, cursor=page['next_cursor'])
        assert following['chats'][0]['id'] == 'tie-e'
        legacy = await db.get_user_chats_page('owner', limit=1, cursor='2026-01-02T00:00:00+00:00|0')
        assert legacy['chats'][0]['id'] == 'tie-f'
    asyncio.run(isolated(scenario))


def test_legacy_message_cursor_retains_its_boundary():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await pool.execute("""
            INSERT INTO chats(user_id,chat_id,message_text,created_at) VALUES
                (7,'oldest','old','2026-01-01T00:00:00Z'),
                (7,'middle','middle','2026-01-02T00:00:00Z'),
                (7,'newest','new','2026-01-03T00:00:00Z');
        """)
        first = await db.get_user_chats_page('owner', limit=1)
        assert first['chats'][0]['id'] == 'newest'
        old_cursor = first['next_cursor'].rsplit('|', 1)[0]
        second = await db.get_user_chats_page('owner', limit=1, cursor=old_cursor)
        assert second['chats'][0]['id'] == 'middle'
        assert len(db.parse_chats_cursor(second['next_cursor'])) == 3
    asyncio.run(isolated(scenario))


@pytest.mark.parametrize('source,user_id', [
    ('parent', 8), ('parent', -1), ('deleted', 7), ('missing', 7), ('bot-only', -1),
])
def test_fork_rejects_foreign_deleted_and_bot_sources_without_allocating(source, user_id):
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await pool.execute("""
            INSERT INTO chats(user_id,chat_id,message_text,is_from_bot,message_id) VALUES
                (7,'parent','question',FALSE,'question'),
                (-1,'parent','answer',TRUE,'point'),
                (7,'deleted','question',FALSE,'question'),
                (-1,'deleted','answer',TRUE,'point'),
                (-1,'bot-only','answer',TRUE,'point');
            INSERT INTO chat_sidebar_meta(chat_id,user_id,is_favorite) VALUES ('parent',8,TRUE);
        """)
        assert await db.mark_chat_deleted('deleted', 7)
        assert await db.fork_chat(source, 'point', 'forbidden-child', user_id) is None
        assert not await pool.fetchval("SELECT 1 FROM chats_forks WHERE child_chat_id='forbidden-child'")
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id='forbidden-child'")
        assert not await pool.fetchval("SELECT 1 FROM chat_types_agent WHERE chat_id='forbidden-child'")
    asyncio.run(isolated(scenario))


def test_nonweb_collision_backfill_and_lazy_ownership_keep_legacy_web_and_bot_paths():
    async def scenario(db, pool):
        await pool.execute("""
            INSERT INTO chats(user_id,chat_id,message_text,gateway_target) VALUES
                (7,'tg','tg','telegram'), (7,'max-chat','max','MAX'), (7,'mobile-chat','mobile','mobile'),
                (7,'legacy-web','old',NULL), (7,'main-web','web','main'), (7,'sigma-web','web','sigma');
            INSERT INTO chat_types_agent(chat_id,user_id) VALUES
                ('tg',7),('max-chat',7),('mobile-chat',7),('empty-web',7),('bot-type',-1);
            INSERT INTO chat_sidebar_meta(chat_id,user_id,renamed_title,is_favorite) VALUES
                ('tg',7,'Telegram title',TRUE), ('legacy-web',7,'Web title',TRUE);
            INSERT INTO chat_sidebar_meta(chat_id,user_id,auto_title) VALUES ('legacy-web',-1,'Bot title');
            INSERT INTO chats_forks(child_chat_id,parent_chat_id,point_id,user_id)
                SELECT 'tg-fork','tg',id,7 FROM chats WHERE chat_id='tg';
        """)
        await pool.execute(MANUAL_SQL)
        for chat_id in ['tg', 'max-chat', 'mobile-chat', 'tg-fork']:
            assert await db.get_chat_mini_agent(chat_id, 7) is None
            assert not await db.set_chat_favorite(chat_id, 7, True)
            assert not await db.mark_chat_deleted(chat_id, 7)
            assert not await db.rename_chat(chat_id, 7, 'Collision')
            assert await db.update_chat_mini_agent(chat_id, 7, mini_agent_name='Collision') is None
            row = await pool.fetchrow('SELECT * FROM chat_sidebar_meta WHERE chat_id=$1 AND user_id=7', chat_id)
            if row:
                assert row['mini_agent_type'] is None and row['mini_agent_name'] is None
            assert await db.fork_chat(chat_id, 'point', 'forbidden-child', 7) is None
        before = await pool.fetch('SELECT * FROM chat_sidebar_meta ORDER BY chat_id,user_id')
        await pool.execute(MANUAL_SQL)
        await db.ensure_sidebar_meta_for_user('owner')
        assert before == await pool.fetch('SELECT * FROM chat_sidebar_meta ORDER BY chat_id,user_id')
        rows = await db.get_user_chats_summary('owner')
        assert {row['id'] for row in rows} == {'legacy-web', 'main-web', 'sigma-web', 'empty-web'}
        for row in rows:
            identity(row)
        assert await pool.fetchval("SELECT renamed_title FROM chat_sidebar_meta WHERE chat_id='tg'") == 'Telegram title'
        assert (await db.get_user_chats_page('owner', include='tg'))['total'] == 4
        assert await db.search_user_messages('owner', 'max') == []
        bot = await pool.fetchrow("SELECT * FROM chat_sidebar_meta WHERE user_id=-1")
        assert bot['auto_title'] == 'Bot title'
        assert bot['mini_agent_name'] is None and bot['mini_agent_type'] is None
        await pool.execute("INSERT INTO chats(user_id,chat_id,gateway_target) VALUES (7,'late-tg','telegram')")
        await db.ensure_sidebar_meta_for_user('owner')
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id='late-tg'")
    asyncio.run(isolated(scenario))


def test_owned_lists_and_search_use_latest_bot_preview_but_not_foreign_or_nonweb_rows():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await db.allocate_chat('owned', 7)
        await pool.execute("""
            INSERT INTO chats(user_id,chat_id,message_text,is_from_bot,gateway_target,created_at) VALUES
                (7,'owned','needle question',FALSE,'main','2026-01-01T01:00:00Z'),
                (7,'second','other question',FALSE,'sigma','2026-01-01T01:30:00Z'),
                (-1,'owned',repeat('answer',100),TRUE,NULL,'2026-01-01T02:00:00Z'),
                (8,'owned','foreign message',FALSE,'main','2026-01-01T03:00:00Z'),
                (-1,'owned','telegram answer',TRUE,'telegram','2026-01-01T04:00:00Z'),
                (8,'foreign-chat','not ours',FALSE,'main','2026-01-01T05:00:00Z'),
                (-1,'foreign-chat','foreign bot',TRUE,'main','2026-01-01T06:00:00Z'),
                (-1,'bot-only','bot only',TRUE,'main','2026-01-01T07:00:00Z');
        """)
        rows = await db.get_user_chats_summary('owner')
        assert [row['id'] for row in rows] == ['owned', 'second']
        assert rows[0]['last_message'] == 'answer' * 100
        assert rows[0]['last_from_bot'] is True
        page = await db.get_user_chats_page('owner', limit=1)
        assert page['chats'][0]['last_message'] == ('answer' * 100)[:db.CHATS_PREVIEW_CHARS]
        assert page['chats'][0]['last_from_bot'] is True
        assert page['chats'][0]['timestamp'].startswith('2026-01-01T02:00:00')
        results = await db.search_user_messages('owner', 'needle')
        assert results[0]['last_message'] == 'answer' * 100
        assert results[0]['snippet'] == 'needle question'
        assert await db.search_user_messages('owner', 'telegram') == []
    asyncio.run(isolated(scenario))


@pytest.mark.parametrize('source,user_id', [
    ('parent', 8), ('parent', -1), ('deleted', 7), ('missing', 7), ('tg', 7),
])
def test_http_sidebar_mutations_and_fork_return_404_for_disallowed_sources(monkeypatch, source, user_id):
    import importlib
    from unittest.mock import MagicMock

    import httpx

    monkeypatch.setattr('kafka.KafkaProducer', MagicMock())
    module = importlib.import_module('app.app')

    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        monkeypatch.setattr(module, 'db', db)
        await pool.execute("""
            INSERT INTO chats(user_id,chat_id,message_text,is_from_bot,message_id,gateway_target) VALUES
                (7,'parent','question',FALSE,'question','main'),
                (-1,'parent','answer',TRUE,'point','main'),
                (7,'deleted','question',FALSE,'question','main'),
                (-1,'deleted','answer',TRUE,'point','main'),
                (7,'tg','question',FALSE,'question','telegram'),
                (-1,'tg','answer',TRUE,'point','telegram');
        """)
        assert await db.mark_chat_deleted('deleted', 7)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app),
                                     base_url='http://test') as client:
            for route, extra in [
                ('favorite', {'is_favorite': True}), ('delete', {}),
                ('rename', {'new_title': 'Intruder'}), ('mini-agent', {'mini_agent_name': 'Intruder'}),
                ('fork', {'point': 'point'}),
            ]:
                response = await client.post('/chat/' + route, json={
                    'chat_id': source, 'user_id': user_id, **extra,
                })
                assert response.status_code == 404, (route, response.text)
        assert await pool.fetchval('SELECT count(*) FROM chats_forks') == 0
        assert await pool.fetchval('SELECT count(*) FROM chat_types_agent') == 0
    asyncio.run(isolated(scenario))


def test_messenger_session_creation_cannot_allocate_web_identity(monkeypatch):
    async def scenario(db, pool):
        import httpx
        import app.app as application
        await pool.execute(MANUAL_SQL)
        monkeypatch.setattr(application, 'db', db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application.app), base_url='http://test') as client:
            for source in [None, 'telegram', 'max', 'mobile']:
                body = {'user_id': 7}
                if source is not None:
                    body['gateway_target'] = source
                r = await client.post('/chat/new', json=body)
                assert r.status_code == 200
                cid = r.json()['chat_id']
                assert await pool.fetchval('SELECT 1 FROM chat_sidebar_meta WHERE chat_id=$1', cid) is None
                assert await pool.fetchval('SELECT 1 FROM chat_types_agent WHERE chat_id=$1', cid) is None
                assert await db.get_chat_mini_agent(cid, 7) is None
                assert not await db.rename_chat(cid, 7, 'Not web')
                assert not await db.set_chat_favorite(cid, 7, True)
    asyncio.run(isolated(scenario))


@pytest.mark.parametrize('read_path', ['list', 'identity', 'history'])
@pytest.mark.parametrize('source', ['message', 'type', 'fork'])
def test_legacy_identityless_metadata_is_repaired_when_web_ownership_appears(read_path, source):
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await pool.execute("""
            INSERT INTO chat_sidebar_meta(chat_id,user_id,is_favorite,renamed_title)
            VALUES ('late-web',7,TRUE,'Keep the title');
            INSERT INTO chat_sidebar_meta(chat_id,user_id,is_deleted)
            VALUES ('late-deleted',7,TRUE);
        """)
        assert await pool.fetchval("SELECT mini_agent_type FROM chat_sidebar_meta WHERE chat_id='late-web'") is None
        await pool.execute("INSERT INTO chats(user_id,chat_id,message_text,gateway_target) VALUES (7,'late-deleted','Must not revive','sigma')")
        if source == 'message':
            await pool.execute("INSERT INTO chats(user_id,chat_id,message_text,gateway_target) VALUES (7,'late-web','First web message','main')")
        elif source == 'type':
            await pool.execute("INSERT INTO chat_types_agent(chat_id,user_id) VALUES ('late-web',7)")
        else:
            await pool.execute("INSERT INTO chats(user_id,chat_id,message_text) VALUES (7,'parent','Hello')")
            point = await pool.fetchval("INSERT INTO chats(user_id,chat_id,message_text,is_from_bot) VALUES (-1,'parent','Answer',TRUE) RETURNING id")
            await pool.execute("INSERT INTO chats_forks(child_chat_id,parent_chat_id,point_id,user_id) VALUES ('late-web','parent',$1,7)",point)
        if read_path == 'list':
            rows = await db.get_user_chats_summary('owner')
            assigned = identity(next(row for row in rows if row['id'] == 'late-web'))
        elif read_path == 'history':
            await db.get_chat_messages('late-web', 'owner')
            assigned = identity(await db.get_chat_mini_agent('late-web', 7))
        else:
            assigned = identity(await db.get_chat_mini_agent('late-web', 7))
        assert identity(await db.get_chat_mini_agent('late-web', 7)) == assigned
        meta = await pool.fetchrow("SELECT * FROM chat_sidebar_meta WHERE chat_id='late-web'")
        assert meta['is_favorite'] and meta['renamed_title'] == 'Keep the title'
        assert not meta['is_deleted']
        assert await db.get_chat_mini_agent('late-deleted', 7) is None
        deleted = await pool.fetchrow("SELECT * FROM chat_sidebar_meta WHERE chat_id='late-deleted'")
        assert deleted['is_deleted'] and deleted['mini_agent_type'] is None
        # A later migration and list refresh cannot replace a custom choice.
        await db.update_chat_mini_agent('late-web', 7, 'purple', 'LateExaXii')
        await pool.execute(MANUAL_SQL)
        await db.get_user_chats_summary('owner')
        assert identity(await db.get_chat_mini_agent('late-web', 7)) == ('purple', 'LateExaXii')
    asyncio.run(isolated(scenario))


def test_concurrent_migration_runners_preserve_identity():
    async def scenario(db, pool):
        await pool.execute("INSERT INTO chats(user_id,chat_id,message_text) VALUES (7,'legacy-concurrent','Hello')")
        await asyncio.gather(pool.execute(MANUAL_SQL), pool.execute(MANUAL_SQL))
        first = identity(await db.get_chat_mini_agent('legacy-concurrent', 7))
        await db.update_chat_mini_agent('legacy-concurrent', 7, 'teal', 'ConcurrentAeon')
        await asyncio.gather(pool.execute(MANUAL_SQL), pool.execute(MANUAL_SQL))
        assert identity(await db.get_chat_mini_agent('legacy-concurrent', 7)) == ('teal', 'ConcurrentAeon')
        assert first[0] in MINI_AGENT_TYPES
    asyncio.run(isolated(scenario))


def test_real_service_initializer_preserves_manually_migrated_identity():
    async def scenario(db, pool):
        await pool.execute("INSERT INTO chats(user_id,chat_id,message_text) VALUES (7,'initializer-chat','Hello')")
        await pool.execute(MANUAL_SQL)
        assigned = identity(await db.get_chat_mini_agent('initializer-chat', 7))
        async with pool.acquire() as conn:
            await DataBaseChats._DataBaseChats__init_db(conn)
        assert identity(await db.get_chat_mini_agent('initializer-chat', 7)) == assigned
        async with pool.acquire() as conn:
            await DataBaseChats._DataBaseChats__init_db(conn)
        assert identity(await db.get_chat_mini_agent('initializer-chat', 7)) == assigned
    asyncio.run(isolated(scenario))


def test_fork_lazily_initializes_parent_and_inherits_view_identity():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await pool.execute("""            CREATE TABLE agent_journal (
                id BIGSERIAL PRIMARY KEY, chat_id TEXT, entry_type TEXT, content TEXT, context JSONB,
                user_id BIGINT, is_archived BOOLEAN, archive_summary TEXT,
                created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ);
            CREATE TABLE chat_rolling_summary (
                chat_id TEXT PRIMARY KEY, summary_text TEXT, covers_messages INT,
                covered_up_to_id INT, updated_at TIMESTAMPTZ);
""")
        await pool.execute("INSERT INTO chats(user_id,chat_id,message_text,is_from_bot,message_id) VALUES (7,'root','hello',FALSE,'user'),(-1,'root','answer',TRUE,'point')")
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id='root'")
        first = await db.fork_chat('root', 'point', 'child', 7)
        assert identity(first) == identity(await db.get_chat_mini_agent('root', 7))
        await db.update_chat_mini_agent('child', 7, 'blue', 'ChildNova')
        # Point belongs to root, but the currently viewed branch supplies identity.
        second = await db.fork_chat('child', 'point', 'grandchild', 7)
        assert identity(second) == ('blue', 'ChildNova')
        assert identity(await db.get_chat_mini_agent('grandchild', 7)) == ('blue', 'ChildNova')
        await db.update_chat_mini_agent('child', 7, 'teal', 'LaterNova')
        assert identity(await db.get_chat_mini_agent('grandchild', 7)) == ('blue', 'ChildNova')
    asyncio.run(isolated(scenario))


def test_fork_identity_failure_rolls_back_whole_fork():
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await pool.execute("""            CREATE TABLE agent_journal (
                id BIGSERIAL PRIMARY KEY, chat_id TEXT, entry_type TEXT, content TEXT, context JSONB,
                user_id BIGINT, is_archived BOOLEAN, archive_summary TEXT,
                created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ);
            CREATE TABLE chat_rolling_summary (
                chat_id TEXT PRIMARY KEY, summary_text TEXT, covers_messages INT,
                covered_up_to_id INT, updated_at TIMESTAMPTZ);
""")
        await pool.execute("INSERT INTO chats(user_id,chat_id,message_text,is_from_bot,message_id) VALUES (7,'root','hello',FALSE,'user'),(-1,'root','answer',TRUE,'point')")
        await db.get_chat_mini_agent('root', 7)
        await pool.execute("""CREATE FUNCTION fail_child_identity() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.chat_id = 'broken' THEN RAISE EXCEPTION 'injected update failure'; END IF;
            RETURN NEW; END $$;
            CREATE TRIGGER fail_child_update BEFORE UPDATE ON chat_sidebar_meta FOR EACH ROW EXECUTE FUNCTION fail_child_identity();""")
        with pytest.raises(asyncpg.PostgresError, match='injected update failure'):
            await db.fork_chat('root', 'point', 'broken', 7)
        assert not await pool.fetchval("SELECT 1 FROM chats_forks WHERE child_chat_id='broken'")
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id='broken'")
        assert not await pool.fetchval("SELECT 1 FROM chat_types_agent WHERE chat_id='broken'")
    asyncio.run(isolated(scenario))


def test_agent_name_resolver_real_postgres_fresh_owned_and_final_tick():
    # Import the real AgentDB without booting LLM/provider modules.
    import sys
    sys.path.insert(0,str(ROOT / 'agent_service/app'))
    from agent.core.db import AgentDB
    from agent.common.mini_agent import mini_agent_system_line
    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        await db.allocate_chat('name-chat', 7, 'pm')
        await db.update_chat_mini_agent('name-chat', 7, 'mint', 'FirstNova')
        agent = AgentDB(); agent.pool=pool
        resolve = agent.get_mini_agent_name
        assert await resolve('name-chat',7) == 'FirstNova'
        assert await resolve('name-chat',8) is None
        await db.update_chat_mini_agent('name-chat', 7, 'purple', 'SecondNova')
        assert await resolve('name-chat',7) == 'SecondNova'
        assert mini_agent_system_line(await resolve('name-chat',7)).endswith('SecondNova.')
        await pool.execute("INSERT INTO agent_loop_tasks(chat_id,user_id,instruction,is_active) VALUES ('name-chat',7,'loop',TRUE)")
        assert await resolve('name-chat',-100,loop_tick=True) == 'SecondNova'
        await pool.execute("UPDATE agent_loop_tasks SET is_active=FALSE WHERE chat_id='name-chat'")
        assert await resolve('name-chat',-100,loop_tick=True) == 'SecondNova'
        await db.mark_chat_deleted('name-chat',7)
        assert await resolve('name-chat',7) is None
        assert await resolve('name-chat',-100,loop_tick=True) is None
    asyncio.run(isolated(scenario))


def test_service_initializer_does_not_apply_mini_agent_schema():
    async def scenario(db, pool):
        async with pool.acquire() as conn:
            await DataBaseChats._DataBaseChats__init_db(conn)
            assert not await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema=current_schema() AND table_name='chat_sidebar_meta' "
                "AND column_name IN ('mini_agent_type','mini_agent_name')"
            )
            assert not await conn.fetchval(
                "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname=current_schema() AND p.proname LIKE 'chat_mini_agent_%'"
            )
    asyncio.run(isolated(scenario))


def test_allocate_client_chat_id_is_idempotent_and_owner_guarded():
    from app.chat_owner import ChatOwnerConflict

    async def scenario(db, pool):
        await pool.execute(MANUAL_SQL)
        first = await db.allocate_chat('client-1', 7, mini_agent_type='teal', mini_agent_name='VegaLux')
        assert identity(first) == ('teal', 'VegaLux')
        # Ретрай того же владельца возвращает сохранённую личность, а не новую.
        again = await db.allocate_chat('client-1', 7, mini_agent_type='pink', mini_agent_name='NyxZen')
        assert identity(again) == ('teal', 'VegaLux')
        assert await pool.fetchval("SELECT count(*) FROM chat_types_agent WHERE chat_id='client-1'") == 1
        # Без предложенной личности её заполняет триггер.
        identity(await db.allocate_chat('client-2', 7))
        # Сообщения владельца и бота уже есть (поздний ретрай) — это всё ещё его чат.
        await pool.execute("""INSERT INTO chats(user_id,chat_id,message_text) VALUES
            (7,'with-msg','hi'), (-1,'with-msg','answer'), (8,'foreign-msg','x')""")
        assert identity(await db.allocate_chat('with-msg', 7, mini_agent_type='blue',
                                               mini_agent_name='ExaAeon')) == ('blue', 'ExaAeon')
        # Чужой chat_id занять нельзя ни через chat_types_agent/meta, ни через chats.
        for cid, uid in (('client-1', 8), ('foreign-msg', 7)):
            with pytest.raises(ChatOwnerConflict):
                await db.allocate_chat(cid, uid, mini_agent_type='mint', mini_agent_name='AstraIon')
        assert not await pool.fetchval("SELECT 1 FROM chat_types_agent WHERE chat_id='client-1' AND user_id=8")
        assert not await pool.fetchval("SELECT 1 FROM chat_sidebar_meta WHERE chat_id='foreign-msg'")
        # Удалённый чат повторной аллокацией не воскрешается.
        assert await db.mark_chat_deleted('client-1', 7)
        with pytest.raises(ChatOwnerConflict):
            await db.allocate_chat('client-1', 7)
        # Параллельные ретраи дают одну строку и одну личность.
        results = await asyncio.gather(*(
            db.allocate_chat('race', 7, mini_agent_type='mint', mini_agent_name='AstraIon') for _ in range(5)
        ))
        assert {identity(row) for row in results} == {('mint', 'AstraIon')}
        assert await pool.fetchval("SELECT count(*) FROM chat_sidebar_meta WHERE chat_id='race'") == 1
        with pytest.raises(ValueError):
            await db.allocate_chat('bad', 7, mini_agent_type='robot')
    asyncio.run(isolated(scenario))
