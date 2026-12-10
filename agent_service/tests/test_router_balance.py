import base64
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
os.environ.setdefault('FERNET_KEY', base64.urlsafe_b64encode(b'0' * 32).decode())

from agent.tools.content import tool_router_balance as tb
from agent.core import user_secrets as us
from agent.core.settings import TOOLS_SETTINGS, TOOL_DESCRIPTIONS


@pytest.fixture
def setup(monkeypatch):
    resolver = AsyncMock(return_value=('secret-test-key', None))
    monkeypatch.setattr(tb, 'resolve_router_api_key', resolver)
    monkeypatch.setattr(tb, 'get_router_api_config', lambda: {'base_url': 'https://router.test/api/v1/'})
    requests = []
    state = {'status': 200, 'body': {'data': {'credits': 28.095941914}}}

    def handler(request):
        requests.append(request)
        if 'exception' in state:
            raise state['exception']
        if 'text' in state:
            return httpx.Response(state['status'], text=state['text'])
        return httpx.Response(state['status'], json=state['body'])

    real_client = httpx.AsyncClient
    monkeypatch.setattr(tb.httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return tb.make_check_router_balance_tool(SimpleNamespace()), resolver, requests, state


@pytest.mark.asyncio
async def test_balance(setup):
    tool, resolver, requests, _ = setup
    result = json.loads(await tool.ainvoke({}))
    assert result == {'credits': 28.095941914, 'scope': 'account_balance', 'currency': None}
    assert len(requests) == 1
    assert requests[0].method == 'GET'
    assert str(requests[0].url) == 'https://router.test/api/v1/credits'
    assert requests[0].headers['Authorization'] == 'Bearer secret-test-key'
    assert not requests[0].content
    assert not tool.args
    resolver.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('key,error', [(None, 'Set key in profile'), (None, None), ('кириллица', None), ('key\r\ninjected', None), ('   ', None), ('key with space', None)])
async def test_no_key_or_invalid_key(setup, key, error):
    tool, resolver, requests, _ = setup
    resolver.return_value = key, error
    assert 'error:' in await tool.ainvoke({})
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [401, 403, 429, 500, 302])
async def test_http_errors_do_not_expose_body(setup, status):
    tool, _, requests, state = setup
    state.update(status=status, body={'error': 'secret-test-key'})
    result = await tool.ainvoke({})
    assert f'HTTP {status}' in result
    assert 'secret-test-key' not in result
    assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [{}, {'data': None}, {'data': {'credits': '12'}}, {'data': {'credits': True}}, {'data': {'credits': None}}, [], {'data': {'credits': float('inf')}}])
async def test_invalid_response(setup, body):
    tool, _, _, state = setup
    # text permits Infinity, rejected by the tool even if a provider sends it.
    state['text'] = json.dumps(body)
    assert 'unexpected RouterAI balance response' in await tool.ainvoke({})


@pytest.mark.asyncio
async def test_invalid_json(setup):
    tool, _, _, state = setup
    state['text'] = 'secret-test-key not JSON'
    result = await tool.ainvoke({})
    assert 'unexpected RouterAI balance response' in result
    assert 'secret-test-key' not in result


@pytest.mark.asyncio
@pytest.mark.parametrize('exception', [httpx.ReadTimeout('secret-test-key'), httpx.ConnectError('secret-test-key')])
async def test_network_errors(setup, exception):
    tool, _, _, state = setup
    state['exception'] = exception
    result = await tool.ainvoke({})
    assert 'error:' in result
    assert 'secret-test-key' not in result


@pytest.mark.asyncio
async def test_key_store_error(setup):
    tool, resolver, requests, _ = setup
    resolver.side_effect = RuntimeError('secret-test-key')
    result = await tool.ainvoke({})
    assert 'unable to load' in result
    assert 'secret-test-key' not in result
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize('credits', [0, -0.5, 10])
async def test_numeric_balance(setup, credits):
    tool, _, _, state = setup
    state['body'] = {'data': {'credits': credits}}
    assert json.loads(await tool.ainvoke({}))['credits'] == credits


def test_registration():
    assert 'check_router_balance' in TOOLS_SETTINGS['media_gen']
    assert 'check_router_balance' in TOOL_DESCRIPTIONS
    source = (Path(__file__).resolve().parents[1] / 'app/agent/event_loop.py').read_text()
    assert 'check_router_balance = make_check_router_balance_tool(agent)' in source
    assert '            check_router_balance,' in source


@pytest.mark.asyncio
@pytest.mark.parametrize('owner,stored,expected', [
    ({'user_id': 7}, 'personal', 'personal'),
    ({'user_id': 7}, None, None),
    ({'user_id': 7, 'secret_name': 'tg:42'}, 'chat-key', 'chat-key'),
    ({'user_id': 7, 'secret_name': 'tg:42'}, None, None),
    ({'user_id': 56, 'is_admin': True}, None, 'server-key'),
])
async def test_existing_key_ownership_policy(monkeypatch, owner, stored, expected):
    get_secret = AsyncMock(return_value=stored)
    monkeypatch.setattr(us, 'get_user_secret', get_secret)
    monkeypatch.setattr(us, 'ROUTER_API_KEY', 'server-key')
    agent = SimpleNamespace(_ctx_get=lambda name: owner, db=SimpleNamespace(pool=object()))
    key, error = await us.resolve_router_api_key(agent)
    assert key == expected
    assert bool(error) == (expected is None)
    get_secret.assert_awaited_once_with(agent.db.pool, owner['user_id'], us.ROUTERAI, owner.get('secret_name') or 'default')
