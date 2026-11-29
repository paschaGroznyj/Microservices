import asyncio

from app.agent.common.workspace_access import denied_workspaces, ctx_is_admin


class _Conn:
    def __init__(self, owned): self.owned = owned; self.calls = []
    async def fetch(self, sql, uid, ids):
        self.calls.append((uid, list(ids)))
        return [{"workspace_id": w} for w in ids if (uid, w) in self.owned]


class _Acq:
    def __init__(self, c): self.c = c
    async def __aenter__(self): return self.c
    async def __aexit__(self, *a): return False


class _Pool:
    def __init__(self, c): self.c = c
    def acquire(self): return _Acq(self.c)


class _DB:
    def __init__(self, owned): self.conn = _Conn(owned); self.pool = _Pool(self.conn)


ADMINS = {56: {}}
run = asyncio.run


def test_own_workspace_allowed():
    db = _DB({(7, "aaa111")})
    assert run(denied_workspaces(db, {"user_id": 7}, ["aaa111"], ADMINS)) == []


def test_foreign_workspace_denied():
    db = _DB({(8, "bbb222")})
    assert run(denied_workspaces(db, {"user_id": 7}, ["bbb222"], ADMINS)) == ["bbb222"]


def test_mixed_and_no_ids():
    db = _DB({(7, "aaa111")})
    assert run(denied_workspaces(db, {"user_id": 7}, ["aaa111", "ccc333"], ADMINS)) == ["ccc333"]
    assert run(denied_workspaces(db, {"user_id": 7}, [], ADMINS)) == []


def test_admin_skips_check():
    db = _DB(set())
    assert run(denied_workspaces(db, {"user_id": 56}, ["zzz999"], ADMINS)) == []
    assert db.conn.calls == []


def test_media_key_owner_admin_flag_wins():
    # TG/MAX: user_id = tg id, решает вычисленный is_admin
    assert ctx_is_admin({"user_id": 56, "media_key_owner": {"is_admin": False}}, ADMINS) is False
    assert ctx_is_admin({"user_id": 1, "media_key_owner": {"is_admin": True}}, ADMINS) is True


def test_no_user_or_db_denies():
    assert run(denied_workspaces(None, {"user_id": 7}, ["aaa111"], ADMINS)) == ["aaa111"]
    assert run(denied_workspaces(_DB(set()), {}, ["aaa111"], ADMINS)) == ["aaa111"]
