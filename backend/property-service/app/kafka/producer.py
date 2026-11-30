"""Kafka publishing for property-service (shared.kafka EnvelopeProducer with fast failure).

Two modes:
  publish(...)              raises BrokerUnavailable; state-changing routes turn it into 503
  publish_best_effort(...)  logs and continues (property.viewed must never fail a read)
"""
import logging
import threading
from typing import Any, Protocol

from app.config import settings
from shared.kafka import EnvelopeValidationError, EventEnvelope
from shared.kafka.producer import EnvelopeProducer

logger = logging.getLogger("property_service.kafka")


class BrokerUnavailable(Exception):
    """Kafka could not accept the event."""


class Publisher(Protocol):
    def publish(self, topic: str, envelope: EventEnvelope, key: str) -> None: ...


class _FastFailProducer(EnvelopeProducer):
    """EnvelopeProducer that fails within seconds (not 60 s) when the broker is down."""

    def __init__(self, bootstrap_servers: str, client_id: str):
        from kafka import KafkaProducer

        self._producer = KafkaProducer(
            bootstrap_servers=bootstrap_servers, client_id=client_id, acks="all", retries=3,
            max_block_ms=3000, request_timeout_ms=5000, api_version_auto_timeout_ms=3000,
        )


class KafkaPublisher:
    _lock = threading.Lock()
    _producer: EnvelopeProducer | None = None

    def publish(self, topic: str, envelope: EventEnvelope, key: str) -> None:
        try:
            with KafkaPublisher._lock:
                if KafkaPublisher._producer is None:
                    KafkaPublisher._producer = _FastFailProducer(settings.kafka_bootstrap_servers, "property-service")
                producer = KafkaPublisher._producer
            producer.publish(topic, envelope, key=key, timeout_s=5)
        except EnvelopeValidationError:
            raise
        except Exception as exc:  # noqa: BLE001 - broker down, timeout, ...
            logger.warning("kafka_publish_failed topic=%s key=%s error=%s", topic, key, exc)
            with KafkaPublisher._lock:
                KafkaPublisher._producer = None
            raise BrokerUnavailable(str(exc)) from exc


_publisher = KafkaPublisher()


def get_publisher() -> Publisher:
    """FastAPI dependency. Tests override it with a recording fake."""
    return _publisher


def publish_best_effort(pub: Publisher, topic: str, envelope: EventEnvelope, key: str) -> bool:
    try:
        pub.publish(topic, envelope, key)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("event_not_published topic=%s key=%s trace_id=%s error=%s",
                       topic, key, envelope.trace_id, exc)
        return False


def publish_or_fail(pub: Publisher, topic: str, envelope, key: str) -> None:
    """For state-changing routes: call BEFORE committing. Broker down -> 503 BROKER_UNAVAILABLE
    (the caller rolls back, so nothing is stored); an invalid envelope -> 500 INTERNAL_ERROR."""
    from shared.errors import AppError

    try:
        pub.publish(topic, envelope, key)
    except EnvelopeValidationError:
        raise AppError(500, "INTERNAL_ERROR", "Unexpected server error.") from None
    except Exception:  # noqa: BLE001 - BrokerUnavailable or anything from the client library
        raise AppError(503, "BROKER_UNAVAILABLE",
                       "Event broker unavailable. Nothing was saved; please try again.") from None
