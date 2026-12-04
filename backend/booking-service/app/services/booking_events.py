"""Broker-confirmed request acceptance and transactional outcome staging."""

from functools import lru_cache
from typing import Protocol

from kafka.errors import KafkaError
from sqlalchemy.orm import Session

from app.config import settings
from app.models.outbox import BookingOutbox
from app.kafka.topics import PRODUCES
from shared.errors import AppError
from shared.kafka.envelope import EventEnvelope
from shared.kafka.producer import EnvelopeProducer
from shared.kafka.topics import BOOKING_REQUESTED


class BookingPublisher(Protocol):
    def accept(self, session: Session, event: EventEnvelope, *, property_id: int) -> None:
        """Acknowledge a request in Kafka or stage an outcome in MySQL."""


class BookingKafkaProducer(EnvelopeProducer):
    """Reuse shared validation and acks with a bounded metadata wait."""

    def __init__(self, client_id: str):
        from kafka import KafkaProducer

        self._producer = KafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers, client_id=client_id,
            acks="all", retries=3, enable_idempotence=True, allow_auto_create_topics=False,
            max_block_ms=4000, request_timeout_ms=5000, delivery_timeout_ms=10000,
        )

    def publish_booking(self, event: EventEnvelope, property_id: int) -> None:
        self.publish(event.event_type, event, key=str(property_id), timeout_s=10)


def stage_booking_event(session: Session, event: EventEnvelope, property_id: int) -> None:
    if event.event_type not in PRODUCES or event.event_type == BOOKING_REQUESTED:
        raise ValueError("Only Booking outcomes can be staged in the outbox")
    if event.payload.get("property_id") != property_id:
        raise ValueError("Booking event partition key does not match the payload")
    session.add(BookingOutbox(
        property_id=property_id, event_key=event.idempotency_key, envelope=event.model_dump(mode="json"),
    ))


@lru_cache(maxsize=1)
def get_request_producer() -> BookingKafkaProducer:
    return BookingKafkaProducer("booking-api")


class KafkaBookingPublisher:
    def accept(self, session: Session, event: EventEnvelope, *, property_id: int) -> None:
        if event.event_type != BOOKING_REQUESTED:
            stage_booking_event(session, event, property_id)
            return
        if event.payload.get("property_id") != property_id:
            raise ValueError("Booking event partition key does not match the payload")
        try:
            get_request_producer().publish_booking(event, property_id)
        except (KafkaError, OSError, TimeoutError) as exc:
            raise AppError(503, "BROKER_UNAVAILABLE", "Kafka did not acknowledge the booking request.") from exc


def get_booking_publisher() -> BookingPublisher:
    return KafkaBookingPublisher()
