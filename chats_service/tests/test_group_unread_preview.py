"""/unread отдаёт превью непрочитанного: стопка авторов и последнее сообщение."""
import asyncio
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import group_chat
from app.db.group_chat_db import GroupChatDB


class _Conn:
    def __init__(self, authors, last):
        self.authors, self.last, self.args = authors, last, []
    async def fetch(self, sql, *a):
        self.args.append(a)
        return self.authors
    async def fetchrow(self, sql, *a):
        return self.last


class _Pool:
    def __init__(self, conn):
        self.conn = conn
    def acquire(self):
        pool = self
        class _Ctx:
            async def __aenter__(self):
                return pool.conn
            async def __aexit__(self, *e):
                return False
        return _Ctx()


def _db(conn):
    db = GroupChatDB.__new__(GroupChatDB)
    db.pool = _Pool(conn)
    async def room(uid):
        return {"id": 1}
    db.get_room_by_uid = room
    return db


def test_preview_authors_newest_first():
    authors = [{"id": 105, "user_id": 2, "username": "Анна"},
               {"id": 110, "user_id": 3, "username": "Илья"},
               {"id": 103, "user_id": 4, "username": "Олег"},
               {"id": 108, "user_id": 5, "username": "Мария"}]
    last = {"id": 110, "user_id": 3, "username": "Илья", "text": "Привет",
            "created_at": datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc), "files": 0}
    conn = _Conn(authors, last)
    p = asyncio.run(_db(conn).unread_preview("global", 56, 100))
    assert [a["username"] for a in p["authors"]] == ["Илья", "Мария", "Анна", "Олег"]
    assert [a["username"] for a in asyncio.run(_db(conn).unread_preview("global", 56, 100, 2))["authors"]] == ["Илья", "Мария"]
    assert p["authors_total"] == 4
    assert p["last"]["text"] == "Привет" and p["last"]["id"] == 110
    assert p["last"]["created_at"].startswith("2026-12-10T18:00")
    assert conn.args[0] == (1, 56, 100)


def test_preview_none_without_unread():
    assert asyncio.run(_db(_Conn([], None)).unread_preview("global", 56, 100)) is None


class _FakeDB:
    def __init__(self, unread, preview=None, fail=False):
        self.unread, self.preview, self.fail, self.calls = unread, preview, fail, []
    async def read_state(self, room_uid, viewer_id):
        return {"my_last_read_id": 100, "unread": self.unread, "last_id": 100 + self.unread}
    async def unread_preview(self, room_uid, viewer_id, mark):
        self.calls.append((room_uid, viewer_id, mark))
        if self.fail:
            raise RuntimeError("boom")
        return self.preview


def _get(db):
    app = FastAPI()
    app.include_router(group_chat.router)
    group_chat.bind(db, None)
    try:
        return TestClient(app).get("/group/global/unread", params={"viewer_id": 56})
    finally:
        group_chat.bind(None, None)


def test_endpoint_returns_preview():
    db = _FakeDB(3, {"last": {"id": 103}, "authors": [], "authors_total": 1})
    r = _get(db)
    assert r.status_code == 200 and r.json()["preview"]["last"]["id"] == 103
    assert db.calls == [("global", 56, 100)]


def test_endpoint_skips_preview_when_read():
    db = _FakeDB(0)
    r = _get(db)
    assert r.json()["preview"] is None and db.calls == []


def test_endpoint_preview_error_keeps_counter():
    r = _get(_FakeDB(2, fail=True))
    assert r.status_code == 200 and r.json()["reads"]["unread"] == 2 and r.json()["preview"] is None
