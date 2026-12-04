"""Run the Booking request worker or either deletion consumer group."""

import argparse
import logging
from datetime import datetime, timezone
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import repository as repo
from app.database.connection import get_mysql_engine, get_session_factory
from app.kafka.deletion import DeletionWorker
from app.kafka.process import stop_on_signal
from app.kafka.topics import BOOKING_WORKER_GROUP
from app.models.reservations import Reservation
from app.schemas.reservations import BookingPriceBreakdown, BookingRequestBody, EntityId
from app.services.booking_events import stage_booking_event
from app.services.deletion import GUEST_REASON, PROPERTY_REASON, cancel_for_deletion, lock_request_fences
from app.services.pricing import night_count
from app.services.request_intents import is_authorized
from app.services.property_client import PropertyClient, PropertyRecord, get_property_client
from app.services.status import ReservationStatus as Status
from shared.auth import create_access_token
from shared.errors import AppError
from shared.kafka.consumer import PermanentError, TransientError, run_consumer
from shared.kafka.envelope import EventEnvelope, new_event
from shared.kafka.topics import BOOKING_PENDING, BOOKING_REJECTED, BOOKING_REQUESTED, GUEST_DELETED, PROPERTY_DELETED

CONSUMER_GROUP = BOOKING_WORKER_GROUP
ACTOR = "service:booking-worker"


class RequestedBooking(BookingRequestBody):
    reservation_id: UUID
    guest_id: EntityId


def _validate(event: EventEnvelope) -> tuple[RequestedBooking, UUID]:
    try:
        request = RequestedBooking.model_validate(event.payload)
        trace_id = UUID(event.trace_id)
        night_count(request.check_in, request.check_out)
        if (
            event.event_type != BOOKING_REQUESTED
            or event.entity.entity_type != "reservation"
            or event.entity.entity_id != str(request.reservation_id)
            or event.actor_id != f"guest:{request.guest_id}"
            or event.idempotency_key != f"{BOOKING_REQUESTED}:{request.reservation_id}"
        ):
            raise ValueError("Booking envelope does not match its request payload")
    except (ValidationError, ValueError) as exc:
        # Pydantic errors can contain guest_message. Leave the original in the DLQ record only.
        raise PermanentError("Invalid booking.requested payload or identity") from exc
    return request, trace_id


def _duplicate_key(exc: IntegrityError) -> bool:
    return bool(exc.orig.args and exc.orig.args[0] == 1062)


class BookingWorker:
    def __init__(self, sessions: sessionmaker, properties: PropertyClient):
        self.sessions = sessions
        self.properties = properties

    def __call__(self, event: EventEnvelope) -> None:
        request, trace_id = _validate(event)
        try:
            with self.sessions() as session:
                session.connection(execution_options={"isolation_level": "READ COMMITTED"})
                if repo.already_processed(session, CONSUMER_GROUP, event.idempotency_key):
                    return
                if not is_authorized(session, event):
                    raise PermanentError("Booking request has no matching authorization receipt")
            with self.sessions.begin() as session:
                # Set isolation on the connection before the savepoint or any SQL.
                session.connection(execution_options={"isolation_level": "READ COMMITTED"})
                try:
                    with session.begin_nested():
                        repo.mark_processed(session, CONSUMER_GROUP, event.idempotency_key)
                except IntegrityError as exc:
                    if not _duplicate_key(exc):
                        raise
                    return
                self._apply(session, event, request, trace_id)
        except AppError as exc:
            if exc.status_code >= 500:
                raise TransientError("Property Service is unavailable") from exc
            raise
        except DBAPIError as exc:
            if isinstance(exc, IntegrityError):
                raise
            raise TransientError("Booking storage operation failed") from exc

    def _apply(
        self, session: Session, event: EventEnvelope, request: RequestedBooking,
        trace_id: UUID,
    ) -> None:
        guest_fence, property_fence = lock_request_fences(session, request.guest_id, request.property_id)
        booking = BookingRequestBody.model_validate(
            request.model_dump(exclude={"reservation_id", "guest_id"}),
        )
        reservation = repo.get_reservation(session, request.reservation_id)
        if reservation is None:
            reservation = repo.create_processing_request(
                session, request.reservation_id, booking, guest_id=request.guest_id,
                actor_id=event.actor_id, trace_id=trace_id, accepted_at=event.timestamp,
            )
        else:
            reservation = repo.get_reservation(session, request.reservation_id, for_update=True)
            fields = booking.model_dump()
            if request.guest_id != reservation.guest_id or any(
                getattr(reservation, field) != value for field, value in fields.items()
            ):
                raise PermanentError("Reservation already exists with a different request")
            if reservation.status != Status.PROCESSING:
                return
            trace_id = UUID(reservation.trace_id)

        if guest_fence.deleted_at is not None or property_fence.deleted_at is not None:
            cancel_for_deletion(
                session, reservation, trace_id=trace_id, host_id=property_fence.host_id,
                reason=GUEST_REASON if guest_fence.deleted_at is not None else PROPERTY_REASON,
            )
            return

        # The outer transaction keeps both locks through hold insertion and commit.
        repo.acquire_property_lock(session, request.property_id)
        listing_exists = repo.lock_property_availability(session, request.property_id)
        prop = None
        if request.check_in < datetime.now(timezone.utc).date():
            reason = "DATES_UNAVAILABLE"
        elif not listing_exists:
            reason = "PROPERTY_NOT_FOUND"
        elif repo.has_host_block(session, request.property_id, request.check_in, request.check_out):
            reason = "DATES_UNAVAILABLE"
        else:
            # Fetch listing metadata only. A dated response may reflect a stale
            # Property projection. Host blocks and Booking holds are read in SQL.
            prop = self.properties.get(
                request.property_id, bearer=f"Bearer {create_access_token('booking-worker', 'service')}",
                trace_id=event.trace_id,
            )
            reason = self._rejection_reason(request, prop)
        if reason is None:
            try:
                with session.begin_nested():
                    reservation = repo.create_reservation_from_worker(
                        session, request.reservation_id, host_id=prop.host_id,
                        nightly_price=prop.nightly_price, cleaning_fee=prop.cleaning_fee,
                        actor_id=ACTOR, trace_id=trace_id, property_locked=True,
                        night_conflict_for_update=False,
                    )
            except repo.NightConflict:
                reason = "DATES_UNAVAILABLE"
            except IntegrityError as exc:
                if not _duplicate_key(exc) or "uq_reservation_nights_property_date" not in str(exc.orig):
                    raise
                reason = "DATES_UNAVAILABLE"

        if reason is not None:
            if prop is not None:
                reservation.host_id = prop.host_id
            repo.change_reservation_status(
                session, request.reservation_id, Status.REJECTED, actor_id=ACTOR, trace_id=trace_id, reason=reason,
            )
        self._stage_outcome(session, reservation, trace_id, reason)

    @staticmethod
    def _rejection_reason(request: RequestedBooking, prop: PropertyRecord | None) -> str | None:
        if prop is None or prop.status != "active":
            return "PROPERTY_NOT_FOUND"
        if request.guest_count > prop.capacity:
            return "CAPACITY_EXCEEDED"
        return None

    @staticmethod
    def _stage_outcome(session: Session, reservation: Reservation, trace_id: UUID, reason: str | None) -> None:
        payload = {
            "reservation_id": reservation.reservation_id, "property_id": reservation.property_id,
            "guest_id": reservation.guest_id,
        }
        if reason is not None:
            topic = BOOKING_REJECTED
            payload["reason"] = reason
        else:
            topic = BOOKING_PENDING
            nights = night_count(reservation.check_in, reservation.check_out)
            price = BookingPriceBreakdown(
                nights=nights, nightly_price=reservation.nightly_price, cleaning_fee=reservation.cleaning_fee,
                subtotal=reservation.subtotal, service_fee=reservation.service_fee, total=reservation.total,
                currency=reservation.currency,
            )
            payload.update(
                host_id=reservation.host_id, check_in=reservation.check_in.isoformat(),
                check_out=reservation.check_out.isoformat(), nights=nights, price_breakdown=price.model_dump(mode="json"),
            )
        event = new_event(
            topic, source_service=ACTOR.removeprefix("service:"), actor_id=ACTOR, entity_type="reservation",
            entity_id=reservation.reservation_id, trace_id=str(trace_id), payload=payload,
        )
        stage_booking_event(session, event, reservation.property_id)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("consumer", choices=("requests", GUEST_DELETED, PROPERTY_DELETED), nargs="?", default="requests")
    consumer = parser.parse_args().consumer
    logging.basicConfig(level=logging.INFO)
    if not settings.jwt_secret:
        raise RuntimeError("Set JWT_SECRET before starting the Booking worker.")
    schema = inspect(get_mysql_engine())
    required = {
        "reservations", "reservation_nights", "reservation_status_history",
        "property_locks", "booking_processed_events", "booking_outbox", "booking_request_intents",
        "booking_deletion_fences",
    }
    if consumer == "requests":
        required.update(("properties", "availability_blocks"))
    missing = required.difference(schema.get_table_names())
    if missing:
        raise RuntimeError(f"Apply Booking migrations before starting the worker. Missing: {', '.join(sorted(missing))}")
    if not any(column["name"] == "host_id" for column in schema.get_columns("booking_request_intents")):
        raise RuntimeError("Apply Booking migration 07 to add the authorization receipt host snapshot.")
    if consumer == "requests":
        topic, group = BOOKING_REQUESTED, CONSUMER_GROUP
        handler = BookingWorker(get_session_factory(), get_property_client())
    else:
        topic = consumer
        group = "booking-guest-cleanup" if topic == GUEST_DELETED else "booking-property-cleanup"
        handler = DeletionWorker(get_session_factory())
    run_consumer(
        [topic], group, handler, bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id=group, stop_event=stop_on_signal(),
    )


if __name__ == "__main__":
    main()
