import asyncio
import ast
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock
import pytest
import fakeredis.aioredis
import run_status


def test_defaults():
    source = Path(run_status.__file__).read_text()
    assert 'AGENT_RUN_TTL", "900"' in source
    assert 'AGENT_LOOP_TTL", "900"' in source


def test_redis_heartbeat(monkeypatch):
    async def scenario():
        r = fakeredis.aioredis.FakeRedis(decode_responses=True)
        monkeypatch.setattr(run_status, '_redis', r)
        # Lua is tested against real Redis in integration script, fakeredis needs lua extra.
        await run_status.mark_running('c', 'r')
        await run_status.mark_loop('c')
        old = await r.get(run_status._key('c'))
        await r.expire(run_status._key('c'), 5)
        await r.expire(run_status._loop_key('c'), 5)
        assert not await run_status.heartbeat('c', 'old')
        assert await r.ttl(run_status._key('c')) <= 5
        assert await run_status.heartbeat('c', 'r')
        assert await r.ttl(run_status._key('c')) > 895
        assert await r.ttl(run_status._loop_key('c')) > 895
        assert await r.get(run_status._key('c')) == old
        await run_status.clear_running('c', request_id='r')
        assert not await run_status.heartbeat('c', 'r')
        assert await r.get(run_status._key('c')) is None
        await run_status.mark_running('c', 'new')
        await r.expire(run_status._key('c'), 5)
        assert not await run_status.heartbeat('c', 'r')
        await r.delete(run_status._loop_key('c'))
        assert await run_status.heartbeat('c', 'new')
        assert not await r.exists(run_status._loop_key('c'))
        await r.set(run_status._key('c'), 'broken')
        assert not await run_status.heartbeat('c', 'new')
        await r.aclose()
    asyncio.run(scenario())


def test_elapsed_not_reset(monkeypatch):
    async def scenario():
        r = AsyncMock(); r.pttl.return_value = 899000
        monkeypatch.setattr(run_status, '_redis', r)
        elapsed, ttl = await run_status._compute_elapsed_from_ttl('c', time.time()-4000)
        assert 3999 <= elapsed <= 4001
        assert ttl == 899
    asyncio.run(scenario())


def test_gateway_activity_routes():
    # Exercise exact production route functions without importing all gateway services.
    src = Path(run_status.__file__).with_name('app.py').read_text()
    tree = ast.parse(src)
    funcs = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in ('bot_stream','bot_status')]
    for node in funcs:
        node.decorator_list = []; node.returns = None
        for arg in node.args.args: arg.annotation = None
    mod = ast.Module(body=funcs, type_ignores=[])
    import types
    from fastapi import HTTPException
    async def scenario():
        heartbeat = AsyncMock(); broadcast = AsyncMock()
        ns = {'pending_requests':{'r':'c'},'run_status':types.SimpleNamespace(heartbeat=heartbeat,append_reasoning_chunk=AsyncMock(return_value=1)), 'broadcast':broadcast,'HTTPException':HTTPException,'logger':types.SimpleNamespace(info=lambda *a:None,warning=lambda *a:None)}
        exec(compile(mod, '<actual gateway routes>', 'exec'), ns)
        for kind in ('flow','ws_diff','live','reasoning_end','final_commit'):
            p = types.SimpleNamespace(request_id='r',chunk='x',kind=kind,flow={'ev':'tool_start'},diff={},id=None)
            await ns['bot_stream'](p)
        await ns['bot_status'](types.SimpleNamespace(request_id='r',status='working'))
        assert heartbeat.await_count == 6
        for call in heartbeat.await_args_list: assert call.args == ('c','r')
        with pytest.raises(HTTPException): await ns['bot_status'](types.SimpleNamespace(request_id='unknown',status='x'))
        assert heartbeat.await_count == 6
    asyncio.run(scenario())


def test_sigma_route_is_lease_only():
    p = Path(run_status.__file__).parents[1] / 'api_gateway_sigma' / 'app.py'
    tree = ast.parse(p.read_text())
    node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'bot_stream')
    node.decorator_list=[]; node.args.args[0].annotation=None
    async def scenario():
        from types import SimpleNamespace
        hb=AsyncMock(return_value=True)
        ns={'run_status':SimpleNamespace(heartbeat=hb)}
        exec(compile(ast.Module(body=[node],type_ignores=[]),'<actual sigma route>','exec'),ns)
        assert await ns['bot_stream'](SimpleNamespace(chat_id='c',request_id='r')) == {'ok':True}
        hb.assert_awaited_once_with('c','r')
    asyncio.run(scenario())


def test_bot_lease_route():
    # /internal/bot_lease: only renews the lease, never broadcasts to the chat.
    src = Path(run_status.__file__).with_name('app.py').read_text()
    tree = ast.parse(src)
    funcs = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'bot_lease']
    assert len(funcs) == 1
    for node in funcs:
        node.decorator_list = []; node.returns = None
        for arg in node.args.args: arg.annotation = None
    import types
    from fastapi import HTTPException
    async def scenario():
        heartbeat = AsyncMock(return_value=True); broadcast = AsyncMock()
        ns = {'pending_requests': {'r': 'c'}, 'run_status': types.SimpleNamespace(heartbeat=heartbeat),
              'broadcast': broadcast, 'HTTPException': HTTPException}
        exec(compile(ast.Module(body=funcs, type_ignores=[]), '<bot_lease>', 'exec'), ns)
        assert (await ns['bot_lease'](types.SimpleNamespace(request_id='r', chat_id=None)))['renewed']
        await ns['bot_lease'](types.SimpleNamespace(request_id='gone', chat_id='c2'))
        assert [c.args for c in heartbeat.await_args_list] == [('c', 'r'), ('c2', 'gone')]
        broadcast.assert_not_awaited()
        with pytest.raises(HTTPException):
            await ns['bot_lease'](types.SimpleNamespace(request_id='gone', chat_id=None))
    asyncio.run(scenario())
