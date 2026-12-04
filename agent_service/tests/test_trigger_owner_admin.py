"""Права автотриггера: админ-категории только если автор триггера — админ."""
import pytest

el = pytest.importorskip("agent.event_loop")


@pytest.fixture(autouse=True)
def admins(monkeypatch):
    monkeypatch.setattr(el, "ADMINS_BY_USER_ID", {56: {}})
    monkeypatch.setattr(el, "ADMINS_BY_TG_ID", {111: {"user_id": 56}})
    monkeypatch.setattr(el, "ADMINS_BY_MAX_ID", {222: {"user_id": 56}})


@pytest.mark.parametrize("owner,ok", [
    ({"user_id": 56, "source": "web"}, True),
    ({"user_id": 111, "source": "tg"}, True),
    ({"user_id": 222, "source": "max"}, True),
    # id есть, но не в своём пространстве
    ({"user_id": 56, "source": "tg"}, False),
    ({"user_id": 111, "source": "web"}, False),
    ({"user_id": 57, "source": "web"}, False),
    ({"user_id": 56, "source": None}, False),
    ({"user_id": None, "source": "web"}, False),
    ({"user_id": "x", "source": "web"}, False),
    (None, False),
    ("56", False),
])
def test_trigger_owner_is_admin(owner, ok):
    assert el.trigger_owner_is_admin(owner) is ok


def test_admin_role_has_no_personal_data():
    r = el.trigger_admin_role({"user_id": 56, "source": "web", "trigger_id": 7})
    assert "trigger_id=7" in r and "56" not in r.replace("trigger_id=7", "")


@pytest.mark.parametrize("owner,chat_owner,expected", [
    ({"user_id": 12239, "source": "web"}, None, 12239),
    ({"user_id": "56", "source": "web"}, 999, 56),
    ({"user_id": 111, "source": "tg"}, None, 56),      # админ из TG -> его web id
    ({"user_id": 222, "source": "max"}, None, 56),
    ({"user_id": 333, "source": "tg"}, 12239, 12239),  # не админ: владелец личного чата
    ({"user_id": 333, "source": "tg"}, None, None),    # группа без владельца
    ({"user_id": 0, "source": "web"}, None, None),
    ({"user_id": -1, "source": "web"}, None, None),
    ({"user_id": None, "source": "web"}, 0, None),
    (None, None, None),
    ("56", None, None),
])
def test_trigger_workspace_owner(owner, chat_owner, expected):
    assert el.trigger_workspace_owner(owner, chat_owner) == expected
