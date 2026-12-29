"""update журнала: полная перезапись по entry_id, точечная замена, только priority."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from agent.tools.journal.journal_handler import handle_journal_operation

OLD = "Старый текст записи про ветку feature/x"


def _db(content=OLD, found=True):
    pool = SimpleNamespace(
        fetchrow=AsyncMock(return_value={"id": 7, "content": content} if found else None),
        execute=AsyncMock(),
    )
    return SimpleNamespace(pool=pool)


def _update(db, **kw):
    kw.setdefault("entry_type", "")
    kw.setdefault("content", "")
    return asyncio.run(handle_journal_operation(db=db, llm=None, chat_id="c1", action="update", **kw))


def _saved(db):
    return db.pool.execute.call_args.args[1]


def test_rewrite_by_id_without_replace():
    db = _db()
    r = _update(db, entry_id=7, content="Новый текст целиком")
    assert r == {"ok": True, "action": "update", "id": 7, "content_updated": True}
    assert _saved(db) == "Новый текст целиком"


def test_rewrite_by_id_with_priority():
    db = _db()
    r = _update(db, entry_id=7, content="Новый текст", priority=1)
    assert r["ok"] and r["priority"] == 1 and r["content_updated"]
    assert _saved(db) == "Новый текст"
    assert db.pool.execute.call_args.args[2] == 1


def test_replace_substring_by_id():
    db = _db()
    r = _update(db, entry_id=7, replace="feature/x", content="feature/y")
    assert r["ok"] and r["content_updated"]
    assert _saved(db) == "Старый текст записи про ветку feature/y"


def test_replace_missing_substring_fails():
    db = _db()
    r = _update(db, entry_id=7, replace="нет такого", content="y")
    assert not r["ok"]
    db.pool.execute.assert_not_called()


def test_priority_only_keeps_text():
    db = _db()
    r = _update(db, entry_id=7, priority=2)
    assert r == {"ok": True, "action": "update", "id": 7, "priority": 2}
    assert _saved(db) == OLD


def test_blank_content_by_id_is_not_rewrite():
    db = _db()
    r = _update(db, entry_id=7, content="   ")
    assert not r["ok"] and "Нечего обновлять" in r["error"]
    db.pool.execute.assert_not_called()


def test_content_without_id_and_replace_rejected():
    db = _db()
    r = _update(db, entry_type="evolution", content="текст")
    assert not r["ok"]
    db.pool.fetchrow.assert_not_called()


def test_rewrite_unknown_id():
    db = _db(found=False)
    r = _update(db, entry_id=999, content="текст")
    assert not r["ok"] and "не найдена" in r["error"]
    db.pool.execute.assert_not_called()
