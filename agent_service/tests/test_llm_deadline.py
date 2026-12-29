"""Real SDKs/local HTTP: idle streams expire; active streams have no total cap."""
import asyncio
import json
import time
import pytest
from agent.core.agent_provider import ModelSpec, build_llm_from_spec
from agent.core.llm_timeout import LLMRequestTimeout, request_timeout_seconds


@pytest.mark.parametrize('bad', ['0', '-1', 'nan', 'inf', 'oops'])
def test_invalid_timeout(monkeypatch, bad):
    monkeypatch.setenv('LLM_REQUEST_TIMEOUT_SECONDS', bad)
    with pytest.raises(ValueError):
        request_timeout_seconds()


def test_default(monkeypatch):
    monkeypatch.delenv('LLM_REQUEST_TIMEOUT_SECONDS', raising=False)
    assert request_timeout_seconds() == 600


@pytest.mark.parametrize('provider', ['openai', 'anthropic'])
@pytest.mark.parametrize('mode', ['headers_hang', 'stream_hang', 'stream_first_hang', 'stream_trickle', 'stream_trickle_invoke', 'stream_stall', 'stream_stall_invoke', 'ok', 'stream_ok'])
def test_local_http_deadline(monkeypatch, provider, mode):
    monkeypatch.setenv('LLM_REQUEST_TIMEOUT_SECONDS', '0.35')
    async def scenario():
        requests = []
        tasks = set()
        closed = asyncio.Event()
        async def handler(reader, writer):
            task = asyncio.current_task(); tasks.add(task)
            try:
                headers = await reader.readuntil(b'\r\n\r\n')
                size = next((int(x.split(b':', 1)[1]) for x in headers.split(b'\r\n') if x.lower().startswith(b'content-length:')), 0)
                payload = json.loads(await reader.readexactly(size)); requests.append(payload)
                if mode == 'headers_hang':
                    await reader.read(); closed.set(); return
                if mode == 'ok':
                    if provider == 'openai':
                        obj = {'id':'local', 'object':'chat.completion', 'choices':[{'index':0,'message':{'role':'assistant','content':'OK'},'finish_reason':'stop'}], 'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}
                    else:
                        obj = {'id':'local', 'type':'message','role':'assistant','model':'local','content':[{'type':'text','text':'OK'}],'stop_reason':'end_turn','stop_sequence':None,'usage':{'input_tokens':1,'output_tokens':1}}
                    data = json.dumps(obj).encode(); writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '+str(len(data)).encode()+b'\r\nConnection: close\r\n\r\n'+data); await writer.drain(); return
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n'); await writer.drain()
                def event(obj):
                    return ((('event: '+obj['type']+'\n') if provider == 'anthropic' else '')+'data: '+json.dumps(obj)+'\n\n').encode()
                if mode == 'stream_first_hang':
                    await reader.read(); closed.set(); return
                if provider == 'anthropic':
                    writer.write(event({'type':'message_start','message':{'id':'local','type':'message','role':'assistant','model':'local','content':[],'usage':{'input_tokens':1,'output_tokens':0}}}))
                    writer.write(event({'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}})); await writer.drain()
                i = 0
                while mode != 'stream_hang':
                    obj = ({'id':'local','object':'chat.completion.chunk','choices':[{'index':0,'delta':{'content':'x'},'finish_reason':None}]} if provider == 'openai' else {'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'x'}})
                    writer.write(event(obj)); await writer.drain(); i += 1
                    if mode == 'stream_ok' or ('trickle' in mode and i >= 25):
                        if provider == 'openai': writer.write(b'data: [DONE]\n\n')
                        else:
                            writer.write(event({'type':'content_block_stop','index':0}));writer.write(event({'type':'message_delta','delta':{'stop_reason':'end_turn','stop_sequence':None},'usage':{'output_tokens':1}}));writer.write(event({'type':'message_stop'}))
                        await writer.drain(); return
                    if 'stall' in mode and i >= 12:
                        await reader.read(); closed.set(); return
                    await asyncio.sleep(.035)
                await reader.read(); closed.set()
            except (ConnectionError, asyncio.IncompleteReadError):
                closed.set()
            finally:
                writer.close(); await writer.wait_closed(); tasks.discard(task)
        server = await asyncio.start_server(handler, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        model = build_llm_from_spec(ModelSpec(tag='local', model='local',provider=provider,base_url=f'http://127.0.0.1:{port}/v1',reasoning={}), api_key='local-test-key')
        # langchain-core 1.x: явный streaming=False отключает и astream, поэтому ставим только True
        if mode.endswith('_invoke'):
            model.streaming = True
        assert model.max_retries == 0
        assert model.llm_request_timeout_seconds == .35
        # Same bound interface used by subagents.
        bound = model.bind_tools([{'name':'noop','description':'noop','parameters':{'type':'object','properties':{}}}])
        start = time.monotonic()
        try:
            if mode == 'ok':
                result = await bound.ainvoke('test'); assert result.content == 'OK'
            elif mode == 'stream_ok' or 'trickle' in mode:
                if model.streaming:
                    result = await bound.ainvoke('test')
                    text = result.content if isinstance(result.content, str) else ''.join(c.get('text', '') for c in result.content)
                    assert text == 'x' * 25
                else:
                    chunks = [c async for c in model.astream('test')]; assert any(c.content for c in chunks)
                    if 'trickle' in mode: assert ''.join(str(c.content) for c in chunks) == 'x' * 25
                if 'trickle' in mode: assert time.monotonic() - start > .7
            else:
                with pytest.raises(LLMRequestTimeout):
                    if mode == 'headers_hang' or model.streaming: await bound.ainvoke('test')
                    else:
                        async for _ in model.astream('test'): pass
                elapsed = time.monotonic() - start
                if 'stall' in mode:
                    # About .4s of live chunks, THEN the .35s inactivity wait.
                    assert .65 < elapsed < 1.8
                else:
                    assert .25 < elapsed < 1.2
                await asyncio.wait_for(closed.wait(), 1)
            assert len(requests) == 1, 'Timeout must not trigger SDK retries'
        finally:
            server.close(); await server.wait_closed()
            for task in list(tasks): task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    asyncio.run(scenario())
