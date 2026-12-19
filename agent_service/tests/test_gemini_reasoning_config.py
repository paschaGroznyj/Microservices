"""Gemini reasoning settings must reach the OpenAI-compatible wire payload."""
import json

import httpx
import pytest
from langchain_core.messages import HumanMessage

from agent.core import agent_provider as ap


def test_gemini_high_reasoning_defaults():
    spec = ap.get_models_registry().models['gemini']
    assert spec.model == 'google/gemini-3.8-flash'
    assert spec.reasoning == {'effort': 'high'}
    assert spec.max_tokens == 32768


@pytest.mark.asyncio
async def test_gemini_reasoning_wire_payload(monkeypatch):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            'id': 'test-gemini', 'object': 'chat.completion', 'created': 0,
            'model': 'google/gemini-3.8-flash',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'OK'},
                         'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 1, 'completion_tokens': 2, 'total_tokens': 3},
        })

    real_cls = ap.ChatOpenAI
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        def factory(**kwargs):
            return real_cls(**kwargs, http_async_client=client, max_retries=0)

        monkeypatch.setattr(ap, 'ChatOpenAI', factory)
        llm = ap.build_llm_from_spec(ap.get_models_registry().models['gemini'], api_key='test-placeholder')
        response = await llm.ainvoke([HumanMessage(content='Return OK')])

    assert response.content == 'OK'
    assert len(requests) == 1
    body = requests[0]
    assert body['model'] == 'google/gemini-3.8-flash'
    assert body['reasoning_effort'] == 'high'
    assert body.get('max_completion_tokens', body.get('max_tokens')) == 32768
    assert 'thinking_budget' not in body and 'thinking_level' not in body


def test_gemini_uses_native_reasoning_without_xml_guidance():
    spec = ap.get_models_registry().models['gemini']
    assert spec.reasoning == {'effort': 'high'}
    assert spec.tool_name_integrity_guidance is False
    assert spec.imitate_tool_status is True
    assert 'gemini' in ap.get_imitate_tool_status_models()

    # Проверяем реальное условие сборки system_content в event_loop.
    import ast
    from pathlib import Path
    source = (Path(ap.__file__).parents[1] / 'event_loop.py').read_text()
    tree = ast.parse(source)
    candidates = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and isinstance(n.test, ast.Attribute)
                  and n.test.attr == 'tool_name_integrity_guidance']
    assert len(candidates) == 1
    from agent.prompts.system_prompt import TOOL_NAME_INTEGRITY_GUIDANCE
    scope = {'model_spec': spec, 'system_content': 'base prompt',
             'TOOL_NAME_INTEGRITY_GUIDANCE': TOOL_NAME_INTEGRITY_GUIDANCE}
    node = ast.Module(body=[candidates[0]], type_ignores=[])
    exec(compile(ast.fix_missing_locations(node), '<production-prompt-gate>', 'exec'), scope)
    assert scope['system_content'] == 'base prompt'
