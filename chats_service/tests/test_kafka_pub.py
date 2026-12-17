"""SafeProducer и /send_message: большой payload не ломает отправку (инцидент 16.12.2026)."""
import importlib
from unittest.mock import MagicMock

import kafka.errors as Errors
import pytest
from fastapi.testclient import TestClient

from app import kafka_pub
from app.kafka_pub import PayloadTooLarge, SafeProducer


class Fut:
    def __init__(self, err=None): self.err = err
    def get(self, timeout=None):
        if self.err: raise self.err
        return "meta"


class FakeKafka:
    """Подмена kafka.KafkaProducer: считает экземпляры, ошибки задаются очередью."""
    made = []

    def __init__(self, **cfg):
        self.cfg, self.sent, self.closed, self.errors = cfg, [], False, []
        FakeKafka.made.append(self)

    def send(self, topic, key=None, value=None, **kw):
        self.sent.append((topic, key, value))
        return Fut(self.errors.pop(0) if self.errors else None)

    def flush(self, timeout=None): pass
    def close(self, timeout=None): self.closed = True


@pytest.fixture
def fake(monkeypatch):
    FakeKafka.made = []
    monkeypatch.setattr("kafka.KafkaProducer", FakeKafka)
    return FakeKafka


def test_config_matches_broker_limit(fake):
    p = SafeProducer(["b:9092"])
    p.send("t", key=1, value={"a": 1}).get()
    cfg = fake.made[0].cfg
    assert cfg["max_request_size"] <= kafka_pub.BROKER_MAX_BYTES
    assert cfg["enable_idempotence"] is False


def test_lazy_no_connect_on_import(fake):
    SafeProducer(["b:9092"])
    assert fake.made == []


def test_too_large_rejected_before_kafka(fake):
    p = SafeProducer(["b:9092"])
    with pytest.raises(PayloadTooLarge):
        p.send("t", key=1, value={"m": "x" * (kafka_pub.MAX_VALUE_BYTES + 1)})
    assert fake.made == []   # до брокера не дошло


def test_broker_error_resets_and_next_send_works(fake):
    p = SafeProducer(["b:9092"])
    p.send("t", key=1, value={"a": 1}).get()
    fake.made[0].errors.append(Errors.KafkaTimeoutError("no ack"))
    with pytest.raises(Errors.KafkaTimeoutError):
        p.send("t", key=1, value={"a": 2}).get()
    assert fake.made[0].closed and p.resets == 1
    p.send("t", key=1, value={"a": 3}).get()   # новый продюсер
    assert len(fake.made) == 2 and fake.made[1].sent[0][2] == b'{"a": 3}'


def test_broker_size_error_maps_to_payload_too_large(fake):
    p = SafeProducer(["b:9092"])
    p._get().errors.append(Errors.MessageSizeTooLargeError("broker"))
    with pytest.raises(PayloadTooLarge):
        p.send("t", key=1, value={"a": 1}).get()
    assert p.resets == 1


def test_custom_serializer_size_counted(fake):
    p = SafeProducer(["b:9092"], value_serializer=lambda v: b"z" * (kafka_pub.MAX_VALUE_BYTES + 1))
    with pytest.raises(PayloadTooLarge):
        p.send("t", value={"small": 1})


# ── /send_message ──────────────────────────────────────────────

@pytest.fixture
def api(fake):
    module = importlib.import_module("app.app")
    module.producer = SafeProducer(["b:9092"])
    return TestClient(module.app), module


def _body(msg="Ку"):
    return {"user_id": 56, "username": "u", "message": msg, "chat_id": "c1",
            "request_id": "r1", "message_id": "m1", "gateway_target": "main"}


def test_send_message_ok_waits_ack(api, fake):
    client, _ = api
    r = client.post("/send_message", json=_body())
    assert r.status_code == 200
    assert fake.made[0].sent[0][0] == "chat-messages"


def test_send_message_413_then_next_message_delivered(api, fake):
    client, _ = api
    big = "x" * (kafka_pub.MAX_VALUE_BYTES + 10)
    assert client.post("/send_message", json=_body(big)).status_code == 413
    r = client.post("/send_message", json=_body("Ку"))
    assert r.status_code == 200
    assert b"\\u041a\\u0443" in fake.made[0].sent[-1][2]


def test_send_message_503_on_failed_ack_then_recovers(api, fake):
    client, module = api
    module.producer.send("warm", value={}).get()
    fake.made[0].errors.append(Errors.KafkaTimeoutError("down"))
    assert client.post("/send_message", json=_body()).status_code == 503
    assert client.post("/send_message", json=_body()).status_code == 200
    assert len(fake.made) == 2
    assert client.get("/health").json()["kafka"]["resets"] == 1
