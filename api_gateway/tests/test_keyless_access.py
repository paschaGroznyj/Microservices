import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException, Request, Response
from gw_shared.model_access import access_params, fetch_access

ROOT = Path(__file__).resolve().parents[2]


def request(query=''):
    return Request({'type': 'http', 'query_string': query.encode(), 'headers': []})


def reply(data, status=200):
    return httpx.Response(status, json=data, request=httpx.Request('GET', 'http://test'))


@pytest.mark.parametrize('gateway', ['api_gateway', 'api_gateway_sigma'])
@pytest.mark.parametrize('messenger', [None, 'tg', 'max'])
def test_catalog_and_access(gateway, messenger):
    async def run():
        tree = ast.parse((ROOT / gateway / 'app.py').read_text())
        funcs = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in {'get_agent_models', 'get_model_access'}]
        for n in funcs:
            n.decorator_list = []
        client = SimpleNamespace(get=AsyncMock())
        access = {'mode': 'keyless', 'keyless': True, 'model': 'gigachat', 'locked': ['gpt']}
        models = [{'id': 'coder', 'locked': True}, {'id': 'gigachat', 'locked': False}]
        responses = [reply({'models': models, 'access': access}), reply(access)]
        if messenger:
            responses = [reply({'chats': [{'chat_id': '-123'}]}), responses[0], reply({'chats': [{'chat_id': '-123'}]}), responses[1]]
        client.get.side_effect = responses
        scope = dict(Request=Request, Response=Response, HTTPException=HTTPException, httpx=httpx,
                     app=SimpleNamespace(state=SimpleNamespace(http_client=client)),
                     SERVICES={'chats': {'url': 'http://chats'}, 'agent_service': {'url': 'http://agent'}},
                     get_current_user=AsyncMock(return_value={'user_id': 42}), access_params=access_params,
                     fetch_access=fetch_access, run_status=SimpleNamespace(register_setting_models=lambda _: None))
        exec(compile(ast.Module(body=funcs, type_ignores=[]), '<routes>', 'exec'), scope)
        q = 'user_id=999' + (f'&messenger={messenger}&chat_id=-123' if messenger else '')
        response = Response()
        result = await scope['get_agent_models'](request(q), response)
        assert result['models'] == models and result['access'] == access
        assert response.headers['cache-control'] == 'no-store'
        assert await scope['get_model_access'](request(q), Response()) == access
        for call in client.get.call_args_list:
            if '/internal/' in call.args[0]:
                assert call.kwargs['params'] == ({'messenger': messenger, 'chat_id': '-123'} if messenger else {'user_id': '42'})
    asyncio.run(run())


@pytest.mark.parametrize('query,status', [('messenger=tg&chat_id=other', 403), ('messenger=max&chat_id=other', 403), ('messenger=evil&chat_id=1', 400), ('chat_id=1', 400), ('messenger=tg', 400)])
def test_invalid_or_foreign_chat(query, status):
    async def run():
        client = SimpleNamespace(get=AsyncMock(return_value=reply({'chats': [{'chat_id': 'mine'}]})))
        with pytest.raises(HTTPException) as e:
            await fetch_access(request(query), {'user_id': 42}, client, 'http://chats', 'http://agent')
        assert e.value.status_code == status
        assert all('/internal/' not in c.args[0] for c in client.get.call_args_list)
    asyncio.run(run())


@pytest.mark.parametrize('data,status', [({}, 200), ({'chats': None}, 200), ({}, 503)])
def test_ownership_fail_closed(data, status):
    async def run():
        client = SimpleNamespace(get=AsyncMock(return_value=reply(data, status)))
        with pytest.raises(HTTPException) as e:
            await access_params(request('messenger=tg&chat_id=1'), {'user_id': 42}, client, 'http://chats')
        assert e.value.status_code == 502
    asyncio.run(run())
