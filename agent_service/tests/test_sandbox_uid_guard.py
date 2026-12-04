"""get_or_create_sandbox_uid не выдаёт UID на user_id <= 0 (общий 0 у автотриггеров)."""
import asyncio

import pytest

dbm = pytest.importorskip("agent.core.db")


class _Pool:
    def __init__(self): self.calls = 0
    def acquire(self):
        self.calls += 1
        raise AssertionError("БД не должна вызываться")


@pytest.mark.parametrize("uid", [0, -1, "0", None, "x"])
def test_no_uid_for_fake_users(uid):
    db = object.__new__(dbm.AgentDB) if hasattr(dbm, "AgentDB") else None
    if db is None:
        pytest.skip("класс БД не найден")
    db.pool = _Pool()
    assert asyncio.run(db.get_or_create_sandbox_uid(uid)) is None
    assert db.pool.calls == 0
