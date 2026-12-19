import asyncio
import contextvars
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from agent.core.llm_timeout import LLMRequestTimeout
import agent.event_loop as el
from tests.test_process_query import Harness


def test_retry_bypassed():
    async def scenario():
        model = SimpleNamespace(ainvoke=AsyncMock(side_effect=LLMRequestTimeout('timeout')))
        with pytest.raises(LLMRequestTimeout):
            await el._invoke_with_retry(model, [], iteration=0)
        model.ainvoke.assert_awaited_once()
    asyncio.run(scenario())


def test_stream_retry_and_fallback_bypassed():
    async def scenario():
        calls = []
        async def stream(*a, **k):
            calls.append(1)
            raise LLMRequestTimeout('timeout')
            yield
        model = SimpleNamespace(astream=stream,ainvoke=AsyncMock())
        with pytest.raises(LLMRequestTimeout):
            await el._astream_collect(model, [], iteration=0)
        assert len(calls) == 1
        model.ainvoke.assert_not_awaited()
    asyncio.run(scenario())


def test_main_run_returns_error_after_timeout(monkeypatch, fast_sleep):
    h = Harness(monkeypatch)
    h.models["coder"].script = [LLMRequestTimeout('LLM request timeout after 600s; generation aborted')]
    result = h.run(request_id='timeout-test')
    assert result['success'] is False
    assert 'Превышено время ожидания модели' in result['message']
    assert len(h.models["coder"].calls) == 1


def test_sigma_activity_from_existing_stream(monkeypatch):
    async def scenario():
        http = SimpleNamespace(post=AsyncMock())
        redis = SimpleNamespace(publish=AsyncMock())
        ctx = contextvars.ContextVar('sigma-test'); ctx.set({'chat_id':'c'})
        fake = SimpleNamespace(_request_ctx=ctx,_get_http_client=AsyncMock(return_value=http),_get_redis=AsyncMock(return_value=redis))
        monkeypatch.setattr(el, 'GATEWAY_SIGMA_URL','http://sigma-local')
        for _ in range(3):
            await el.HarnessAgent._publish_sigma_stream(fake,'r',{'kind':'flow'})
        assert redis.publish.await_count == 3
        http.post.assert_awaited_once_with('http://sigma-local/internal/bot_stream',json={'chat_id':'c','request_id':'r'},timeout=2)
        ctx.get()['lease_sent_at'] -= 31
        await el.HarnessAgent._publish_sigma_stream(fake,'r',{'kind':'live'})
        assert http.post.await_count == 2
    asyncio.run(scenario())


def test_lite_timeout_does_not_try_next_provider(monkeypatch, fast_sleep):
    h=Harness(monkeypatch)
    models=[SimpleNamespace(ainvoke=AsyncMock(side_effect=LLMRequestTimeout('timeout'))),SimpleNamespace(ainvoke=AsyncMock())]
    h.agent.llm_lite=models[0]
    h.agent.llm_lite_fallbacks=[models[1]]
    with pytest.raises(LLMRequestTimeout):
        asyncio.run(h.agent._lite_ainvoke([]))
    models[0].ainvoke.assert_awaited_once()
    models[1].ainvoke.assert_not_awaited()


def test_subagent_timeout_returns_tool_result(monkeypatch):
    from agent.tools.subAgents.make_subagent import make_subagent_tool
    from agent.core.agent_provider import ModelSpec,build_llm_from_spec
    monkeypatch.setenv('LLM_REQUEST_TIMEOUT_SECONDS','.1')
    async def scenario():
        closed=asyncio.Event(); tasks=set(); requests=[]
        async def handler(reader,writer):
            task=asyncio.current_task();tasks.add(task)
            try:
                h=await reader.readuntil(b'\r\n\r\n');requests.append(h)
                n=next(int(x.split(b':',1)[1]) for x in h.split(b'\r\n') if x.lower().startswith(b'content-length:'))
                await reader.readexactly(n)
                await reader.read();closed.set()
            finally:
                writer.close();await writer.wait_closed();tasks.discard(task)
        server=await asyncio.start_server(handler,'127.0.0.1',0)
        port=server.sockets[0].getsockname()[1]
        model=build_llm_from_spec(ModelSpec(tag='local',model='local',base_url=f'http://127.0.0.1:{port}/v1'),api_key='local-key')
        fake=SimpleNamespace(llm=model,AGENT_MODELS={'coder':model},_ctx_get=lambda k,d=None:d,_send_status=AsyncMock(),current_request_id='r')
        from langchain_core.tools import StructuredTool
        dummy=StructuredTool.from_function(lambda: 'ok',name='noop',description='Local test tool')
        tool=make_subagent_tool(fake, parent_tools=[dummy])
        try:
            result=await tool.ainvoke({'agent_name':'code_writer','task':'local timeout test','allowed_tools':['noop'],'max_iter':2})
            assert 'timeout' in result.lower()
            assert len(requests)==1
            await asyncio.wait_for(closed.wait(),1)
        finally:
            server.close();await server.wait_closed()
            for task in list(tasks):task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    asyncio.run(scenario())
