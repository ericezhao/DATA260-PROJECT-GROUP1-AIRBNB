"""Recoverable expiration of Booking holds awaiting the host."""

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.database import repository as repo
from app.database.connection import get_session_factory
from app.kafka.process import stop_on_signal
from app.models.reservations import utc_now
from app.services.booking_events import stage_booking_event
from app.services.status import ReservationStatus as Status
from shared.kafka.envelope import new_event
from shared.kafka.topics import BOOKING_CANCELLED

logger = logging.getLogger(__name__)
ACTOR = "service:booking-worker"
REASON = "hold_expired"


def expire_due(sessions: sessionmaker, *, now: datetime | None = None, limit: int = 100) -> int:
    now = utc_now() if now is None else now
    with sessions() as session:
        identifiers = repo.overdue_hold_ids(session, now, limit)
    expired = 0
    for identifier in identifiers:
        with sessions.begin() as session:
            reservation_id = UUID(identifier)
            row = repo.get_reservation(session, reservation_id, for_update=True)
            if row is None or row.status != Status.PENDING_HOST or not repo.host_deadline_due(session, identifier, now):
                continue
            repo.change_reservation_status(
                session, reservation_id, Status.EXPIRED, actor_id=ACTOR, trace_id=UUID(row.trace_id), reason=REASON,
            )
            event = new_event(
                BOOKING_CANCELLED, source_service="booking-worker", actor_id=ACTOR,
                entity_type="reservation", entity_id=identifier, trace_id=row.trace_id, payload={
                    "reservation_id": identifier, "property_id": row.property_id, "guest_id": row.guest_id,
                    "host_id": row.host_id, "check_in": row.check_in.isoformat(), "check_out": row.check_out.isoformat(),
                    "previous_status": Status.PENDING_HOST.value, "cancelled_by": ACTOR, "cancellation_reason": REASON,
                },
            )
            stage_booking_event(session, event, row.property_id)
        expired += 1
    return expired


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = stop_on_signal()
    sessions = get_session_factory()
    while not stop.is_set():
        try:
            count = expire_due(sessions)
            if count:
                logger.info("Expired %d Booking holds", count)
            if count < 100:
                stop.wait(15)
        except OperationalError:
            logger.warning("Booking expiration storage unavailable; retrying", exc_info=True)
            stop.wait(5)


if __name__ == "__main__":
    main()
