"""send_message без заголовков Authentik падал: X-Authentik-Name = None → .encode."""
import app as gw


def test_cookie_login_without_headers_uses_session_username():
    assert gw.sender_identity({}, {"username": "ivanov-1234567", "user_id": 5}) == (
        "ivanov-1234567", "ivanov-1234567")


def test_authentik_headers_decode_latin1_name():
    raw = "Павел Солдаткин".encode("utf-8").decode("latin-1")
    h = {"X-Authentik-Username": "pisoldatkin-2149725", "X-Authentik-Name": raw}
    assert gw.sender_identity(h, {"username": "x"}) == (
        "pisoldatkin-2149725", "Павел Солдаткин")


def test_username_header_without_name_falls_back_to_login():
    h = {"X-Authentik-Username": "pisoldatkin-2149725"}
    assert gw.sender_identity(h, {"username": "pisoldatkin-2149725"}) == (
        "pisoldatkin-2149725", "pisoldatkin-2149725")


def test_already_utf8_name_kept():
    h = {"X-Authentik-Name": "Иван Иванов"}
    assert gw.sender_identity(h, {"username": "u"})[1] == "Иван Иванов"


def test_send_message_has_no_raw_header_encode():
    import inspect
    src = inspect.getsource(gw.send_message)
    assert 'get("X-Authentik-Name").encode' not in src


def test_display_name_wins_over_authentik_name():
    raw = "Павел Солдаткин".encode("utf-8").decode("latin-1")
    h = {"X-Authentik-Username": "pisoldatkin-2149725", "X-Authentik-Name": raw}
    assert gw.sender_identity(h, {"username": "x"}, "Паша") == ("pisoldatkin-2149725", "Паша")


def test_empty_display_name_keeps_old_order():
    assert gw.sender_identity({}, {"username": "ivanov-1"}, None) == ("ivanov-1", "ivanov-1")
    assert gw.sender_identity({}, {"username": "ivanov-1"}, "") == ("ivanov-1", "ivanov-1")
