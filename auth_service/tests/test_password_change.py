"""/profile/password/*: смена пароля из профиля, лимит неверных попыток."""
import pytest


class _FakeRedis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def incr(self, k):
        self.d[k] = int(self.d.get(k, 0)) + 1
        return self.d[k]

    async def expire(self, k, s):
        return True

    async def delete(self, k):
        self.d.pop(k, None)


@pytest.fixture()
def redis(app_module):
    r = _FakeRedis()
    app_module._redis = r
    return r


def _chg(client, cur="oldpass1", new="newpass2", uid=7):
    return client.post("/profile/password/change",
                       json={"user_id": uid, "current_password": cur, "new_password": new})


def test_status_password_account(client, fake_db):
    r = client.post("/profile/password/status", json={"user_id": 7})
    assert r.status_code == 200
    assert r.json() == {"username": "ivanov-1234567", "has_password": True}
    fake_db.get_password_kind_by_id.assert_awaited_once_with(7)


def test_status_external_account(client, fake_db):
    fake_db.get_password_kind_by_id.return_value = ("ivanov", "external")
    assert client.post("/profile/password/status", json={"user_id": 7}).json()["has_password"] is False


@pytest.mark.parametrize("uid", [None, "7", 0, -1, True])
def test_status_rejects_bad_user_id(client, fake_db, uid):
    assert client.post("/profile/password/status", json={"user_id": uid}).status_code == 400
    fake_db.get_password_kind_by_id.assert_not_awaited()


def test_change_ok(client, fake_db, redis):
    redis.d["pwdchg:fail:7"] = 2
    r = _chg(client)
    assert r.status_code == 200 and r.json() == {"ok": True}
    fake_db.change_password.assert_awaited_once_with(7, "oldpass1", "newpass2")
    assert "pwdchg:fail:7" not in redis.d


@pytest.mark.parametrize("cur,new,code,field", [
    ("", "newpass2", "current_required", "current_password"),
    ("oldpass1", "", "new_required", "new_password"),
    ("oldpass1", "123", "password_length", "new_password"),
    ("oldpass1", "x" * 73, "password_length", "new_password"),
    ("oldpass1", "пароль123", "password_layout", "new_password"),
    ("samepass", "samepass", "same_password", "new_password"),
])
def test_change_validation(client, fake_db, cur, new, code, field):
    r = _chg(client, cur, new)
    assert r.status_code == 400
    assert (r.json()["code"], r.json()["field"]) == (code, field)
    fake_db.change_password.assert_not_awaited()


def test_wrong_current_counts_and_locks(client, fake_db, redis):
    fake_db.change_password.return_value = "wrong_password"
    texts = []
    for _ in range(5):
        r = _chg(client)
        assert r.status_code == 401 and r.json()["field"] == "current_password"
        texts.append(r.json()["detail"])
    assert texts[0] == "Текущий пароль неверный"
    assert "Осталось попыток: 1" in texts[3]
    r = _chg(client)
    assert r.status_code == 429 and r.json()["code"] == "too_many_attempts"
    assert fake_db.change_password.await_count == 5


@pytest.mark.parametrize("res,status,code", [
    ("external", 409, "external_account"),
    ("not_found", 404, "user_not_found"),
    ("changed_meanwhile", 409, "changed_meanwhile"),
])
def test_change_other_results(client, fake_db, res, status, code):
    fake_db.change_password.return_value = res
    r = _chg(client)
    assert r.status_code == status and r.json()["code"] == code


def test_passwords_not_logged(client, fake_db, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _chg(client, "oldSecret9", "newSecret9")
    fake_db.change_password.return_value = "wrong_password"
    _chg(client, "oldSecret9", "newSecret9")
    assert "oldSecret9" not in caplog.text and "newSecret9" not in caplog.text
