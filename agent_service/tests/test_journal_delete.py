"""POST /web/memory/{chat_id}/journal/delete: удаление записей журнала из UI."""
import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.api import memory_api


def _client(monkeypatch, owner=True, deleted=(), total=0):
    conn = MagicMock()
    conn.fetchval = AsyncMock(side_effect=lambda sql, *a: (1 if owner else None) if 'SELECT 1' in sql else total)
    conn.fetch = AsyncMock(return_value=[{'id': i} for i in deleted])
    pool = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(memory_api, '_db', SimpleNamespace(pool=pool))
    app = FastAPI(); app.include_router(memory_api.memory_router)
    return TestClient(app), conn


def test_delete_scoped_to_chat(monkeypatch):
    c, conn = _client(monkeypatch, deleted=[5, 7], total=3)
    r = c.post('/web/memory/chat-1/journal/delete', params={'user_id': 56}, json={'ids': [7, 5, 5, 99]})
    assert r.status_code == 200
    assert r.json() == {'deleted': [5, 7], 'total': 3}
    sql, chat_id, ids = conn.fetch.call_args.args
    assert sql.startswith('DELETE FROM agent_journal WHERE chat_id = $1 AND id = ANY(')
    assert chat_id == 'chat-1' and ids == [5, 7, 99]


def test_delete_denied_for_foreign_chat(monkeypatch):
    c, conn = _client(monkeypatch, owner=False)
    r = c.post('/web/memory/chat-1/journal/delete', params={'user_id': 1}, json={'ids': [1]})
    assert r.status_code == 403
    conn.fetch.assert_not_called()


def test_delete_validates_ids(monkeypatch):
    c, conn = _client(monkeypatch)
    assert c.post('/web/memory/x/journal/delete', params={'user_id': 56}, json={'ids': []}).status_code == 422
    assert c.post('/web/memory/x/journal/delete', params={'user_id': 56}, json={'ids': list(range(1, 502))}).status_code == 422
    assert c.post('/web/memory/x/journal/delete', params={'user_id': 56}, json={'ids': [0, -3]}).status_code == 400
    conn.fetch.assert_not_called()
