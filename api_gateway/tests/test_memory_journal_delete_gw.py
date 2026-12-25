"""Гейтвей: POST /api/chats/{id}/memory/journal/delete проксирует в agent_service с user_id из сессии."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gw_shared import memory_gw


def _app(user={'user_id': 56}, status=200, payload=None):
    resp = MagicMock(status_code=status); resp.json.return_value = payload or {'deleted': [3], 'total': 1}
    client = MagicMock(); client.post = AsyncMock(return_value=resp)
    memory_gw.bind(get_client=lambda: client, agent_url='http://agent:8000/', get_user=AsyncMock(return_value=user))
    app = FastAPI(); app.include_router(memory_gw.router)
    return TestClient(app), client


def test_proxy_passes_user_and_ids():
    c, client = _app()
    r = c.post('/api/chats/ch1/memory/journal/delete', json={'ids': [3, 4]})
    assert r.status_code == 200 and r.json() == {'deleted': [3], 'total': 1}
    args, kw = client.post.call_args
    assert args[0] == 'http://agent:8000/web/memory/ch1/journal/delete'
    assert kw['params'] == {'user_id': 56} and kw['json'] == {'ids': [3, 4]}


def test_rejects_bad_input_and_anonymous():
    c, client = _app()
    for body in ({'ids': []}, {'ids': ['1']}, {'ids': [True]}, {'ids': [0]}, {'ids': list(range(1, 502))}, [1]):
        assert c.post('/api/chats/ch1/memory/journal/delete', json=body).status_code == 400, body
    client.post.assert_not_called()
    c2, _ = _app(user=None)
    assert c2.post('/api/chats/ch1/memory/journal/delete', json={'ids': [1]}).status_code == 401


def test_agent_403_passes_through():
    c, _ = _app(status=403)
    assert c.post('/api/chats/ch1/memory/journal/delete', json={'ids': [1]}).status_code == 403
