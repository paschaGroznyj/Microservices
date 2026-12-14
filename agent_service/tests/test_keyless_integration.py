import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import SystemMessage

from agent.core import agent_provider as ap
from agent.core import keyless as kl
from tests.test_process_query import Harness


class Pool:
    def __init__(self, chat_type='private', keys=()):
        self.chat_type = chat_type
        self.keys = set(keys)
        self.lookups = []
        self.tables = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetchrow(self, sql, *args):
        self.tables.append(sql)
        return {'chat_type': self.chat_type, 'added_by_user_id': 56}

    async def fetchval(self, sql, *args):
        self.lookups.append(args)
        return args in self.keys


@pytest.fixture
def enabled(monkeypatch, tmp_path):
    monkeypatch.setenv('KEYLESS_MODEL', 'gigachat')
    monkeypatch.setenv('KEYLESS_TEXTS_FILE', str(tmp_path / 'missing.json'))
    import agent.event_loop as el
    import agent.core.config as config
    for name in ('ADMINS_BY_USER_ID', 'ADMINS_BY_TG_ID', 'ADMINS_BY_MAX_ID'):
        monkeypatch.setattr(el, name, {})
        monkeypatch.setattr(config, name, {})


@pytest.fixture
def backend(enabled, monkeypatch):
    import main
    pool = Pool()
    db = SimpleNamespace(pool=pool, get_selected_skills_for_user=AsyncMock(return_value=[]))
    agent = SimpleNamespace(AGENT_MODELS=ap._REGISTRY.models, db=db,
                            process_query=AsyncMock(return_value={'message': 'MODEL_OK'}),
                            _send_flow=AsyncMock())
    model = SimpleNamespace(process_query=AsyncMock(return_value={'message': 'MODEL_OK'}))
    monkeypatch.setattr(main, 'db', db)
    monkeypatch.setattr(main, 'agent', agent)
    monkeypatch.setattr(main, '_agent', agent)
    monkeypatch.setattr(main, 'llmodel', model)
    return main, pool, agent, model


@pytest.mark.parametrize('target', ['main', 'sigma', 'telegram', 'max'])
@pytest.mark.parametrize('query_type', ['agent', 'model'])
@pytest.mark.parametrize('case', ['saved_disallowed', 'allowed_keyless', 'owner_key', 'group_foreign_key'])
def test_message_gate(backend, target, query_type, case):
    main, pool, agent, model = backend
    messenger = target in ('telegram', 'max')
    prefix = 'tg' if target == 'telegram' else 'max'
    secret_name = f'{prefix}_123' if messenger else 'default'
    pool.keys = {(56, 'cloudru', secret_name)} if case in ('owner_key', 'group_foreign_key') else set()
    if case == 'group_foreign_key':
        pool.chat_type = 'group'
    selected = 'gigachat' if case == 'allowed_keyless' else 'coder'
    payload = dict(user_id=999 if messenger else 56, chat_id='session', message='hello',
                   gateway_target=target, agent_model=selected, type_query=query_type,
                   loop=True, tg_chat_id='123' if messenger else None)
    producer = SimpleNamespace(send_and_wait=AsyncMock())
    asyncio.run(main.handle_message(payload, producer))
    blocked = case == 'saved_disallowed' or (case == 'group_foreign_key' and messenger)
    reply = producer.send_and_wait.await_args.kwargs['value']
    assert reply.get('action') != 'error', reply
    if blocked:
        agent.process_query.assert_not_awaited()
        model.process_query.assert_not_awaited()
        assert 'GigaChat' in reply['message']
        assert reply['loop'] is False
        assert ('/start' in reply['message']) == messenger
    else:
        called = model if query_type == 'model' and not messenger else agent
        called.process_query.assert_awaited_once()
        assert called.process_query.await_args.kwargs['agent_model'] == selected
        assert reply['message'] == 'MODEL_OK'
    if messenger and pool.chat_type == 'private':
        assert pool.lookups == [(56, 'cloudru', secret_name)]
        assert ('telegram_chats' if target == 'telegram' else 'max_chats') in pool.tables[0]
    if messenger and pool.chat_type == 'group':
        assert pool.lookups == []


def get(main, path, params=None):
    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
            return await client.get(path, params=params)
    return asyncio.run(request())


@pytest.mark.parametrize('messenger', [None, 'tg', 'max'])
@pytest.mark.parametrize('case', ['no_key', 'matching_key', 'wrong_key_name', 'group'])
def test_access_http_owner(backend, messenger, case):
    main, pool, _, _ = backend
    name = f'{messenger}_123' if messenger else 'default'
    if case == 'matching_key':
        pool.keys = {(56, 'cloudru', name)}
    elif case in ('wrong_key_name', 'group'):
        pool.keys = {(56, 'cloudru', 'default' if messenger else 'tg_123')}
    if case == 'group':
        pool.chat_type = 'group'
    params = {'user_id': 56} if not messenger else {'user_id': 999, 'messenger': messenger, 'chat_id': '123'}
    access_response = get(main, '/internal/model-access', params)
    assert access_response.status_code == 200
    access = access_response.json()
    keyed = case == 'matching_key'
    assert access['mode'] == ('user' if keyed else 'keyless')
    for path in ('/internal/models', '/api/models'):
        response = get(main, path, params)
        assert response.status_code == 200
        body = response.json()
        assert body['access'] == access
        assert all(m['locked'] == (not keyed and m['id'] != 'gigachat') for m in body['models'])
        if not keyed:
            assert body['default_model'] == 'gigachat'
    if messenger and case == 'group':
        assert pool.lookups == []
    else:
        assert set(pool.lookups) == {(56, 'cloudru', name)}


def test_access_http_validation_and_unscoped(backend):
    main, _, _, _ = backend
    assert get(main, '/internal/model-access').status_code == 400
    assert get(main, '/internal/model-access', {'user_id': 56, 'messenger': 'bad', 'chat_id': '123'}).status_code == 400
    assert get(main, '/internal/model-access', {'user_id': 'bad'}).status_code == 422
    body = get(main, '/internal/models').json()
    assert 'access' not in body
    assert all('locked' not in m for m in body['models'])


def test_access_lookup_exception_is_503(backend, monkeypatch):
    main, _, _, _ = backend
    monkeypatch.setattr(kl, 'access_for_request', AsyncMock(side_effect=RuntimeError('db unavailable')))
    assert get(main, '/internal/model-access', {'user_id': 56}).status_code == 503


@pytest.mark.parametrize('execution', ['event_loop', 'not_loop'])
@pytest.mark.parametrize('mode', ['keyless', 'off', 'personal', 'admin', 'mobile'])
def test_execution_routing_prompt_and_context(enabled, monkeypatch, fast_sleep, execution, mode):
    import agent.event_loop as el
    import agent.not_loop as nl
    h = Harness(monkeypatch)
    a = h.agent
    a._send_flow = AsyncMock()
    base = dict(a.AGENT_MODELS)
    a.AGENT_MODELS = ap.RequestScopedModels(base, lambda: a._ctx_get('cloud_llm_key'),
                                          lambda: a._ctx_get('keyless_model'))
    for llm in base.values():
        llm.script = ['ANSWER']
    monkeypatch.setattr(nl, 'is_first_turn', AsyncMock(return_value=False))
    monkeypatch.setattr(ap, 'llm_for_user_key', lambda *args: None)
    key = SimpleNamespace(value='test-only', provider='cloudru') if mode == 'personal' else None
    monkeypatch.setattr(el, 'resolve_cloud_llm_key', AsyncMock(return_value=key))
    if mode == 'off':
        monkeypatch.setenv('KEYLESS_MODEL', '')
    if mode == 'admin':
        monkeypatch.setattr(el, 'ADMINS_BY_USER_ID', {56: {}})
    params = dict(user_input='hello', request_id='r', user_id=56, chat_id='c', agent_model='coder',
                  gateway_target='mobile' if mode == 'mobile' else 'main')
    if execution == 'event_loop':
        params['database'] = h.db
        result = asyncio.run(a.process_query(**params))
    else:
        result = asyncio.run(nl.LLModel(a).process_query(**params))
    selected = 'gigachat' if mode == 'keyless' else 'coder'
    assert result['message'] == 'ANSWER'
    assert result['agent_model'] == base[selected].model_name
    assert base[selected].calls
    assert not base['coder' if selected == 'gigachat' else 'gigachat'].calls
    prompts = [m.content for m in base[selected].calls[0] if isinstance(m, SystemMessage)]
    assert (kl.system_prompt_block('gigachat') in prompts) == (mode == 'keyless')
    assert a._ctx_get('keyless_model') is None
    assert a.AGENT_MODELS['coder'] is base['coder']


def test_request_local_models_and_lite_concurrent(enabled, monkeypatch):
    h = Harness(monkeypatch)
    a = h.agent
    base = dict(a.AGENT_MODELS)
    a.AGENT_MODELS = ap.RequestScopedModels(base, lambda: a._ctx_get('cloud_llm_key'),
                                          lambda: a._ctx_get('keyless_model'))
    original_lite = a._lite_chain()

    async def request(restricted):
        token = a._request_ctx.set({'keyless_model': 'gigachat' if restricted else None})
        try:
            await asyncio.sleep(0)
            assert a.AGENT_MODELS['coder'] is base['gigachat' if restricted else 'coder']
            assert a.AGENT_MODELS['designer'] is base['gigachat' if restricted else 'designer']
            assert a._lite_chain() == ([base['gigachat']] if restricted else original_lite)
            await asyncio.sleep(0)
            assert a._ctx_get('keyless_model') == ('gigachat' if restricted else None)
        finally:
            a._request_ctx.reset(token)

    async def run():
        await asyncio.gather(request(True), request(False), request(True), request(False))
    asyncio.run(run())
    assert a._lite_chain() == original_lite


@pytest.mark.parametrize('path', ['/internal/model-access', '/internal/models'])
@pytest.mark.parametrize('params', [
    {'user_id': 56, 'messenger': 'tg'},
    {'user_id': 56, 'chat_id': '123'},
    {'user_id': 56, 'messenger': 'tg', 'chat_id': ''},
])
def test_access_rejects_incomplete_chat_scope(backend, path, params):
    main, pool, _, _ = backend
    pool.keys = {(56, 'cloudru', 'default')}
    assert get(main, path, params).status_code == 400
    assert pool.lookups == []


def test_handle_message_access_failure_never_calls_model(backend, monkeypatch):
    main, pool, agent, model = backend
    monkeypatch.setattr(kl, "check_model_access", AsyncMock(side_effect=RuntimeError("lookup failed")))
    producer = SimpleNamespace(send_and_wait=AsyncMock())
    asyncio.run(main.handle_message(dict(user_id=56, chat_id="c", agent_model="gigachat",
                                       message="hello", type_query="agent", gateway_target="main"), prod=producer))
    agent.process_query.assert_not_awaited()
    model.process_query.assert_not_awaited()
    producer.send_and_wait.assert_awaited_once()
    reply = producer.send_and_wait.await_args.kwargs["value"]
    assert "Не удалось проверить доступ" in reply["message"]
    assert reply.get("action") != "error"
