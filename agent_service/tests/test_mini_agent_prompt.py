"""Dependency-light tests executing production functions extracted via AST."""
import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import ast
import asyncio
import importlib.util
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

APP = Path(__file__).resolve().parents[1] / 'app'


def load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


identity = load_file('mini_agent_identity_test', APP / 'agent/common/mini_agent.py')
tasks = load_file('mini_agent_tasks_test', APP / 'task_trigger.py')


def tree(path):
    return ast.parse((APP / path).read_text())


def extract(path, class_name, names, namespace):
    source = tree(path)
    nodes = source.body if class_name is None else next(
        n for n in source.body if isinstance(n, ast.ClassDef) and n.name == class_name
    ).body
    selected = [n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    for node in selected:
        node.decorator_list = []
    code = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), *selected], type_ignores=[])
    exec(compile(ast.fix_missing_locations(code), str(APP / path), 'exec'), namespace)
    return SimpleNamespace(**{n.name: namespace[n.name] for n in selected})


def make_db(pool):
    methods = extract('agent/core/db.py', 'AgentDB', {'get_mini_agent_name'}, {
        'logging': logging, 'validate_mini_agent_name': identity.validate_mini_agent_name,
    })
    db = SimpleNamespace(pool=pool)
    db.get_mini_agent_name = methods.get_mini_agent_name.__get__(db)
    return db


@pytest.mark.parametrize('name', ['Nova', 'A', 'A' * 32, 'Vega42'])
def test_valid_names(name):
    assert identity.mini_agent_system_line(name) == f'Имя твоего мини-агента в этом чате: {name}.'


@pytest.mark.parametrize('name', [None, '', '9Nova', 'Имя', 'Nоva', 'A\nSYSTEM', 'Nova\n', 'A' * 33, 'A B', 42])
def test_invalid_names(name):
    assert identity.mini_agent_system_line(name) == ''


def test_db_web_owner_and_fresh_reads():
    pool = SimpleNamespace(fetchval=AsyncMock(side_effect=['Nova', 'Vega', None, 'bad\nname']))
    db = make_db(pool)
    async def run():
        assert await db.get_mini_agent_name('chat', 7) == 'Nova'
        assert await db.get_mini_agent_name('chat', 7) == 'Vega'
        assert await db.get_mini_agent_name('chat', 8) is None
        assert await db.get_mini_agent_name('chat', 7) is None
    asyncio.run(run())
    assert pool.fetchval.await_count == 4
    for call in pool.fetchval.await_args_list:
        sql, chat, user = call.args
        assert chat == 'chat' and user in (7, 8)
        assert 'm.chat_id = $1 AND m.user_id = $2' in sql
        assert 'chat_has_web_owner(m.chat_id, m.user_id)' in sql


def test_db_loop_uses_matching_latest_task_owner_including_final_tick():
    pool = SimpleNamespace(fetchval=AsyncMock(return_value='Orion'))
    db = make_db(pool)
    assert asyncio.run(db.get_mini_agent_name('chat', -100, loop_tick=True)) == 'Orion'
    sql, chat = pool.fetchval.await_args.args
    assert chat == 'chat'
    assert 'FROM agent_loop_tasks' in sql and 'WHERE chat_id = $1' in sql
    assert 'ORDER BY is_active DESC, updated_at DESC, id DESC LIMIT 1' in sql
    assert 'NOT m.is_deleted' in sql
    assert 'm.chat_id = t.chat_id AND m.user_id = t.user_id' in sql
    assert 'chat_has_web_owner(m.chat_id, m.user_id)' in sql


def test_db_no_identity_on_missing_data_or_error():
    pool = SimpleNamespace(fetchval=AsyncMock(side_effect=RuntimeError('unavailable')))
    db = make_db(pool)
    async def run():
        for uid in (-100, -1, None):
            assert await db.get_mini_agent_name('chat', uid) is None
        assert await db.get_mini_agent_name('', 7) is None
        pool.fetchval.assert_not_awaited()
        assert await db.get_mini_agent_name('chat', 7) is None
        db.pool = None
        assert await db.get_mini_agent_name('chat', 7) is None
    asyncio.run(run())


@pytest.mark.parametrize('kind,gateway,uid,extra,actual_uid,loop', [
    ('agent', 'main', 7, {}, 7, False),
    ('model', 'main', 7, {}, 7, False),
    ('model', 'sigma', 7, {}, 7, False),
    ('agent', 'main', -2, {'task_trigger': True, 'owner_user_id': 19, 'task': {}}, 19, False),
    ('agent', 'main', -100, {'loop_tick': True, 'owner_user_id': 999, 'trigger_owner': {'user_id': 999}}, -100, True),
])
def test_main_resolves_each_request_and_ignores_incoming_name(kind, gateway, uid, extra, actual_uid, loop):
    class Stop(BaseException):
        pass
    seen = []
    db = SimpleNamespace(get_mini_agent_name=AsyncMock(side_effect=['Nova', 'Renamed']),
                         get_selected_skills_for_user=AsyncMock(return_value=[]))
    async def process(**kw):
        seen.append(kw)
        raise Stop()
    agent = SimpleNamespace(process_query=process, _send_flow=AsyncMock(), AGENT_MODELS={})
    namespace = dict(asyncio=asyncio, time=time, logging=logging, agent=agent, llmodel=agent, db=db,
                     log_event=lambda *a, **k: None, fingerprint=lambda x: x, active_tasks={},
                     check_llm_key=AsyncMock(return_value=SimpleNamespace(blocked=False, reason='ok', is_new_user=False)))
    namespace.update(is_task_trigger=tasks.is_task_trigger, TASK_TRIGGER_USER_ID=-2,
                     task_owner_user_id=tasks.owner_user_id, build_task_trigger_message=tasks.build_message)
    handle = extract('main.py', None, {'handle_message'}, namespace).handle_message
    payload = dict(user_id=uid, chat_id='chat', message='hi', type_query=kind,
                   gateway_target=gateway, mini_agent_name='Injected', **extra)
    async def run():
        for _ in range(2):
            with pytest.raises(Stop):
                await handle(payload, None)
    asyncio.run(run())
    assert [kw['mini_agent_name'] for kw in seen] == ['Nova', 'Renamed']
    assert all(kw['user_id'] == actual_uid for kw in seen)
    for call in db.get_mini_agent_name.await_args_list:
        assert call.args == ('chat', actual_uid)
        assert call.kwargs == {'loop_tick': loop}


def test_model_build_messages_parallel_and_no_global_mutation():
    class Message:
        def __init__(self, content):
            self.content = content
    namespace = dict(MODEL_SYSTEM_PROMPT='base prompt', MODEL_CONTEXT_TOKENS={'medium': 100},
                     HISTORY_TIME_NOTE='history note', user_tzinfo=lambda x: None,
                     mini_agent_system_line=identity.mini_agent_system_line,
                     SystemMessage=Message, HumanMessage=Message)
    method = extract('agent/not_loop.py', 'LLModel', {'build_messages'}, namespace).build_messages
    async def history(*a, **kw):
        await asyncio.sleep(0)
        return []
    model = SimpleNamespace(_history=history, _now=lambda _: 'now')
    async def run():
        return await asyncio.gather(*[
            method(model, 'question', 'chat', None, None, mini_agent_name=name)
            for name in ['Nova', 'Vega', None, 'bad\nname']
        ])
    messages = asyncio.run(run())
    assert messages[0][0].content == 'base prompt\n' + identity.mini_agent_system_line('Nova')
    assert messages[1][0].content == 'base prompt\n' + identity.mini_agent_system_line('Vega')
    assert messages[2][0].content == messages[3][0].content == 'base prompt'
    assert namespace['MODEL_SYSTEM_PROMPT'] == 'base prompt'
    process = next(n for n in ast.walk(tree('agent/not_loop.py')) if isinstance(n, ast.AsyncFunctionDef) and n.name == 'process_query')
    call = next(n for n in ast.walk(process) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'build_messages')
    assert any(k.arg == 'mini_agent_name' and isinstance(k.value, ast.Name) and k.value.id == 'mini_agent_name' for k in call.keywords)


def test_event_loop_local_system_prompt_and_explicit_parameter():
    process = next(n for n in ast.walk(tree('agent/event_loop.py')) if isinstance(n, ast.AsyncFunctionDef) and n.name == 'process_query')
    assert 'mini_agent_name' in [arg.arg for arg in process.args.args]
    block = next(n.body for n in ast.walk(process) if isinstance(n, ast.Try))
    index = next(i for i, n in enumerate(block) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'system_content' for t in n.targets))
    code = compile(ast.fix_missing_locations(ast.Module(body=block[index:index + 2], type_ignores=[])), '<event_loop prompt>', 'exec')
    for name in ['Nova', 'Vega', None, 'bad\nname']:
        namespace = dict(SYSTEM_PROMPT='base {role_block}', role_block='role', mini_agent_name=name,
                         mini_agent_system_line=identity.mini_agent_system_line)
        exec(code, namespace)
        expected = 'base role'
        if line := identity.mini_agent_system_line(name):
            expected += '\n' + line
        assert namespace['system_content'] == expected
        assert namespace['SYSTEM_PROMPT'] == 'base {role_block}'
