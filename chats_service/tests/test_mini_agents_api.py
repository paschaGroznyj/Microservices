import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'
import importlib
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr('kafka.KafkaProducer', MagicMock())
    module = importlib.import_module('app.app')
    database = MagicMock()
    database.update_chat_mini_agent = AsyncMock(return_value={
        'chat_id': 'owned', 'user_id': 7, 'mini_agent_type': 'mint', 'mini_agent_name': 'AetherXii',
    })
    database.allocate_chat = AsyncMock(side_effect=lambda chat_id, user_id, type_agent: {
        'chat_id': chat_id, 'user_id': user_id, 'mini_agent_type': 'blue', 'mini_agent_name': 'ExaAeon',
    })
    database.rename_chat = AsyncMock(return_value=True)
    monkeypatch.setattr(module, 'db', database)
    return TestClient(module.app), database


@pytest.mark.parametrize('changes', [
    {'mini_agent_type': 'mint'}, {'mini_agent_name': 'ZyraNova'},
    {'mini_agent_type': 'teal', 'mini_agent_name': 'A1'},
    {'mini_agent_name': 'A' * 32},
])
def test_update_returns_canonical_database_identity(api, changes):
    client, database = api
    response = client.post('/chat/mini-agent', json={'chat_id': 'owned', 'user_id': 7, **changes})
    assert response.status_code == 200
    assert response.json() == database.update_chat_mini_agent.return_value
    database.update_chat_mini_agent.assert_awaited_once_with(
        'owned', 7, changes.get('mini_agent_type'), changes.get('mini_agent_name'),
    )


@pytest.mark.parametrize('changes', [
    {}, {'mini_agent_type': ''}, {'mini_agent_type': 'red'}, {'mini_agent_type': 'Mint'},
    {'mini_agent_type': None}, {'mini_agent_type': []}, {'mini_agent_type': {}},
    {'mini_agent_name': None}, {'mini_agent_name': ''}, {'mini_agent_name': ' '},
    {'mini_agent_name': 'Two Words'}, {'mini_agent_name': 'Zyra-Nova'},
    {'mini_agent_name': 'Элон'}, {'mini_agent_name': 'Élon'}, {'mini_agent_name': '1Elon'},
    {'mini_agent_name': 'A' * 33}, {'mini_agent_name': 'Elon\n'},
    {'mini_agent_name': 'Elon_'}, {'mini_agent_name': 123}, {'mini_agent_name': []},
    {'mini_agent_type': 'mint', 'mini_agent_name': None},
])
def test_invalid_identity_is_422_without_database_write(api, changes):
    client, database = api
    response = client.post('/chat/mini-agent', json={'chat_id': 'owned', 'user_id': 7, **changes})
    assert response.status_code == 422
    database.update_chat_mini_agent.assert_not_awaited()


def test_missing_or_deleted_chat_is_404(api):
    client, database = api
    database.update_chat_mini_agent.return_value = None
    response = client.post('/chat/mini-agent', json={
        'chat_id': 'foreign-or-deleted', 'user_id': 7, 'mini_agent_type': 'mint',
    })
    assert response.status_code == 404


def test_new_chat_allocates_metadata_and_type(api):
    client, database = api
    response = client.post('/chat/new', json={'user_id': 7, 'type_agent': 'research', 'gateway_target': 'main'})
    assert response.status_code == 200
    result = response.json()
    UUID(result['chat_id'])
    assert result['mini_agent_name'] == 'ExaAeon'
    database.allocate_chat.assert_awaited_once_with(result['chat_id'], 7, 'research')


@pytest.mark.parametrize('body', [{}, {'user_id': -1}, {'user_id': 7, 'type_agent': ''}])
def test_new_chat_requires_real_owner(api, body):
    client, database = api
    assert client.post('/chat/new', json=body).status_code == 422
    database.allocate_chat.assert_not_awaited()


def test_rename_checks_owner_and_limits_title(api):
    client, database = api
    database.rename_chat.return_value = False
    assert client.post('/chat/rename', json={
        'chat_id': 'foreign', 'user_id': 7, 'new_title': 'New title',
    }).status_code == 404
    database.rename_chat.reset_mock()
    assert client.post('/chat/rename', json={
        'chat_id': 'owned', 'user_id': 7, 'new_title': 'x' * 201,
    }).status_code == 422
    database.rename_chat.assert_not_awaited()


@pytest.mark.parametrize('route,method,extra', [
    ('favorite', 'set_chat_favorite', {'is_favorite': True}),
    ('delete', 'mark_chat_deleted', {}),
])
@pytest.mark.parametrize('allowed', [True, False])
def test_sidebar_actions_propagate_ownership_result(api, route, method, extra, allowed):
    client, database = api
    action = AsyncMock(return_value=allowed)
    setattr(database, method, action)
    response = client.post('/chat/' + route, json={'chat_id': 'owned', 'user_id': 7, **extra})
    assert response.status_code == (200 if allowed else 404)
    action.assert_awaited_once_with('owned', 7, *extra.values())


def test_missing_fork_source_is_404(api):
    client, database = api
    database.fork_chat = AsyncMock(return_value=None)
    response = client.post('/chat/fork', json={'chat_id': 'missing', 'point': 'point', 'user_id': 7})
    assert response.status_code == 404
    database.fork_chat.assert_awaited_once()


@pytest.mark.parametrize('cursor,expected', [
    (None, None), ('', None),
    ('2026-01-02T03:04:05|12', (12,)),
    ('2026-01-02T03:04:05+00:00|0|chat-a', (0, 'chat-a')),
    ('2026-01-02T03:04:05+00:00|0|chat|with|pipes', (0, 'chat|with|pipes')),
])
def test_chats_cursor_accepts_legacy_and_unique_chat_id(cursor, expected):
    from app.db.chats_tables import DataBaseChats
    parsed = DataBaseChats.parse_chats_cursor(cursor)
    if expected is None:
        assert parsed is None
    else:
        assert parsed[0].utcoffset().total_seconds() == 0
        assert parsed[1:] == expected


@pytest.mark.parametrize('cursor', ['bad', '2026-01-02|x', 'bad|1|chat', '2026-01-02|0|'])
def test_chats_cursor_rejects_malformed(cursor):
    from app.db.chats_tables import DataBaseChats
    with pytest.raises(ValueError):
        DataBaseChats.parse_chats_cursor(cursor)


@pytest.mark.parametrize('route', [None, 'telegram', 'max', 'mobile'])
def test_legacy_and_messenger_allocation_does_not_create_web_owner(api, route):
    client, database = api
    body = {'user_id': 7}
    if route is not None:
        body['gateway_target'] = route
    response = client.post('/chat/new', json=body)
    assert response.status_code == 200
    assert list(response.json()) == ['chat_id']
    UUID(response.json()['chat_id'])
    database.allocate_chat.assert_not_awaited()


def test_sigma_allocation_is_persistent(api):
    client, database = api
    response = client.post('/chat/new', json={'user_id': 7, 'gateway_target': 'sigma'})
    assert response.status_code == 200
    database.allocate_chat.assert_awaited_once_with(response.json()['chat_id'], 7, 'pm')
