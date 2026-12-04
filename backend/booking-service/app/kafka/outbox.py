"""Dispatch committed Booking outcomes independently of the API and worker."""

import logging
from datetime import timedelta

from kafka.errors import KafkaError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import aliased, sessionmaker

from app.database.connection import get_session_factory
from app.kafka.process import stop_on_signal
from app.models.outbox import BookingOutbox
from app.models.reservations import utc_now
from app.services.booking_events import BookingKafkaProducer
from shared.kafka.envelope import EventEnvelope

logger = logging.getLogger(__name__)


def dispatch_one(sessions: sessionmaker, producer: BookingKafkaProducer) -> bool:
    """Lock one due row until ack; a crash before commit can replay its event."""
    older = aliased(BookingOutbox)
    blocked = select(older.id).where(
        older.property_id == BookingOutbox.property_id, older.published_at.is_(None),
        older.id < BookingOutbox.id,
    ).exists()
    with sessions.begin() as session:
        event = session.scalar(
            select(BookingOutbox).where(
                BookingOutbox.published_at.is_(None), BookingOutbox.next_attempt_at <= utc_now(), ~blocked,
            ).order_by(BookingOutbox.id).limit(1).with_for_update(skip_locked=True)
        )
        if event is None:
            return False

        event.attempts += 1
        try:
            envelope = EventEnvelope.model_validate(event.envelope)
            producer.publish_booking(envelope, event.property_id)
        except (KafkaError, OSError, TimeoutError, ValueError) as exc:
            event.last_error = f"{type(exc).__name__}: {str(exc)[:400]}"
            event.next_attempt_at = utc_now() + timedelta(seconds=min(2 ** min(event.attempts, 9), 300))
            logger.warning("booking_outbox_retry id=%s attempts=%s", event.id, event.attempts, exc_info=True)
        else:
            event.published_at = utc_now()
            event.last_error = None
        return True


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = stop_on_signal()
    sessions = get_session_factory()
    producer = None
    try:
        while not stop.is_set():
            try:
                if producer is None:
                    producer = BookingKafkaProducer("booking-outbox")
                if not dispatch_one(sessions, producer):
                    stop.wait(0.5)
            except (KafkaError, OperationalError, OSError) as exc:
                logger.warning("booking_outbox_unavailable: %s", exc)
                stop.wait(2)
    finally:
        if producer is not None:
            producer.close()


if __name__ == "__main__":
    main()
