"""Kafka-продюсер chats_service, который не умирает от одного сообщения.

Инцидент 16.12.2026: продюсер принимал до 10 МБ, брокер режет на 5 МБ
(KAFKA_MESSAGE_MAX_BYTES). Один большой payload получил от брокера
MessageSizeTooLarge, kafka-python 3.x с enable_idempotence=True (дефолт)
счёл это фатальной ошибкой, и Sender абортил ВСЕ следующие батчи до рестарта.
А /send_message звал send()+flush() без .get() и отвечал 200 OK.

Здесь:
- размер сериализованного value проверяется ДО отправки (PayloadTooLarge);
- max_request_size не больше лимита брокера;
- идемпотентность выключена: ошибка роняет один батч, а не продюсер;
- после любой неудачной доставки продюсер закрывается и создаётся заново
  при следующей отправке (страховка от любого другого «вечного» состояния).
"""
import json
import logging
import os
import threading

log = logging.getLogger(__name__)

# Лимит брокера (docker-compose.yml: KAFKA_MESSAGE_MAX_BYTES=5242880).
BROKER_MAX_BYTES = int(os.getenv("KAFKA_MESSAGE_MAX_BYTES", "5242880"))
# Запас под заголовки записи/батча: клиент считает только ключ+значение.
MAX_VALUE_BYTES = int(os.getenv("KAFKA_MAX_VALUE_BYTES", str(BROKER_MAX_BYTES - 64 * 1024)))


class PayloadTooLarge(Exception):
    def __init__(self, size: int, limit: int):
        super().__init__(f"payload {size} B > limit {limit} B")
        self.size = size
        self.limit = limit


def _serialize(value) -> bytes:
    return json.dumps(value).encode("utf-8")


def _key(k) -> bytes:
    return str(k).encode("utf-8")


class _Ack:
    """Обёртка над FutureRecordMetadata: на ошибке доставки сбрасывает продюсер."""

    def __init__(self, owner, inner, fut):
        self._owner, self._inner, self._fut = owner, inner, fut

    def get(self, timeout=None):
        try:
            return self._fut.get(timeout=timeout)
        except Exception as e:
            import kafka.errors as Errors
            self._owner._reset(self._inner, e)
            if isinstance(e, Errors.MessageSizeTooLargeError):
                raise PayloadTooLarge(-1, MAX_VALUE_BYTES) from e
            raise


class SafeProducer:
    """Ленивый пересоздаваемый KafkaProducer с тем же API send()/flush()."""

    def __init__(self, bootstrap_servers, api_version=(4, 1, 0), value_serializer=None, **extra):
        self._ser = value_serializer or _serialize
        self._cfg = dict(
            bootstrap_servers=bootstrap_servers,
            api_version=api_version,
            key_serializer=_key,
            value_serializer=None,           # сериализуем сами, чтобы знать размер
            max_request_size=BROKER_MAX_BYTES,
            enable_idempotence=False,
            **extra,
        )
        self._p = None
        self._lock = threading.Lock()
        self.resets = 0
        self.last_error = None

    def _get(self):
        with self._lock:
            if self._p is None:
                import kafka  # атрибутом, чтобы тесты могли подменить kafka.KafkaProducer
                self._p = kafka.KafkaProducer(**self._cfg)
            return self._p

    def _reset(self, inner, err):
        with self._lock:
            if self._p is not inner:
                return  # уже пересоздан другим потоком
            self._p = None
            self.resets += 1
            self.last_error = f"{type(err).__name__}: {err}"
        log.error(f"[kafka] доставка не прошла, продюсер будет пересоздан: {self.last_error}")
        try:
            inner.close(timeout=0)
        except Exception as e:
            log.warning(f"[kafka] close старого продюсера: {e}")

    def send(self, topic, key=None, value=None, **kw):
        data = value if isinstance(value, (bytes, bytearray)) else self._ser(value)
        if len(data) > MAX_VALUE_BYTES:
            raise PayloadTooLarge(len(data), MAX_VALUE_BYTES)
        inner = self._get()
        try:
            fut = inner.send(topic, key=key, value=data, **kw)
        except Exception as e:
            self._reset(inner, e)
            raise
        return _Ack(self, inner, fut)

    def flush(self, timeout=None):
        p = self._p
        if p is not None:
            p.flush(timeout=timeout)

    def close(self, timeout=None):
        with self._lock:
            p, self._p = self._p, None
        if p is not None:
            p.close(timeout=timeout)

    def state(self) -> dict:
        return {"connected": self._p is not None, "resets": self.resets,
                "last_error": self.last_error}
