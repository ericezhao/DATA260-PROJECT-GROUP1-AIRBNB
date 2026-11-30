"""Serialization and lifecycle mutations shared by the Booking Kafka workers."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session

from app.database import repository as repo
from app.models.deletion import DeletionFence
from app.models.request_intent import BookingRequestIntent
from app.models.reservations import Reservation
from app.schemas.booking_api import ProcessingBooking
from app.schemas.reservations import BookingRequestBody
from app.services.booking_events import stage_booking_event
from app.services.status import ReservationStatus as Status
from shared.kafka.envelope import new_event
from shared.kafka.topics import BOOKING_CANCELLED

GUEST_REASON = "guest_account_deleted"
PROPERTY_REASON = "property_deleted"
ACTOR = "service:booking-worker"


def lock_fence(session: Session, entity_type: str, entity_id: int) -> DeletionFence:
    table = DeletionFence.__table__
    statement = insert(table).values(entity_type=entity_type, entity_id=entity_id)
    session.execute(statement.on_duplicate_key_update(entity_id=table.c.entity_id))
    return session.get(DeletionFence, (entity_type, entity_id), with_for_update=True, populate_existing=True)


def lock_request_fences(session: Session, guest_id: int, property_id: int):
    # All requests acquire these before touching reservation or nightly-hold locks.
    return lock_fence(session, "guest", guest_id), lock_fence(session, "property", property_id)


def deleted_property_owner(session: Session, property_id: int) -> int | None:
    fence = session.get(DeletionFence, ("property", property_id))
    return fence.host_id if fence is not None and fence.deleted_at is not None else None


def guest_is_deleted(session: Session, guest_id: int) -> bool:
    fence = session.get(DeletionFence, ("guest", guest_id))
    return fence is not None and fence.deleted_at is not None


def materialize_accepted_requests(session: Session, fence: DeletionFence) -> None:
    for snapshot in repo.list_accepted_processing_requests(session, fence.entity_type, fence.entity_id):
        pending = ProcessingBooking.model_validate(snapshot)
        # Guest and property cleanup may discover the same accepted request.
        # Serialize creation on its already-committed authorization receipt.
        session.get(BookingRequestIntent, str(pending.reservation_id), with_for_update=True)
        if repo.get_reservation(session, pending.reservation_id, for_update=True) is not None:
            continue
        request = BookingRequestBody(
            property_id=pending.property.property_id, check_in=pending.check_in, check_out=pending.check_out,
            guest_count=pending.guest_count, guest_message=pending.guest_message,
        )
        reservation = repo.create_processing_request(
            session, pending.reservation_id, request, guest_id=pending.guest_id, actor_id=pending.actor_id,
            trace_id=pending.trace_id, accepted_at=pending.booking_datetime,
        )
        reservation.host_id = pending.host_id


def affected_reservations(session: Session, fence: DeletionFence) -> list[Reservation]:
    guest = fence.entity_type == "guest"
    owner = Reservation.guest_id if guest else Reservation.property_id
    eligible = Reservation.status.in_((Status.PROCESSING, Status.PENDING_HOST))
    if guest:
        eligible |= (Reservation.status == Status.APPROVED) & (Reservation.check_in > fence.deleted_at.date())
    # Include all active statuses in the initial snapshot so an approval between
    # this read and a row lock is handled using the newly committed state.
    identifiers = session.scalars(
        select(Reservation.reservation_id).where(
            owner == fence.entity_id, Reservation.status.in_((Status.PROCESSING, Status.PENDING_HOST, Status.APPROVED)),
        ).order_by(Reservation.reservation_id),
    ).all()
    rows = []
    for identifier in identifiers:
        row = session.scalar(
            select(Reservation).where(Reservation.reservation_id == identifier, eligible)
            .with_for_update().execution_options(populate_existing=True),
        )
        if row is not None:
            rows.append(row)
    for property_id in sorted({row.property_id for row in rows if row.status != Status.PROCESSING}):
        repo.acquire_property_lock(session, property_id)
    return rows


def cancel_for_deletion(
    session: Session, row: Reservation, *, reason: str, trace_id: UUID, host_id: int | None,
) -> None:
    identifier = UUID(row.reservation_id)
    previous = row.status
    if previous == Status.PROCESSING and row.host_id is None:
        pending = repo.get_processing_request(session, identifier, include_materialized=True)
        receipt = session.get(BookingRequestIntent, row.reservation_id)
        row.host_id = host_id or (pending["host_id"] if pending else None) or (receipt.host_id if receipt else None)
    repo.change_reservation_status(
        session, identifier, Status.CANCELLED, actor_id=ACTOR, trace_id=trace_id, reason=reason,
    )
    event = new_event(
        BOOKING_CANCELLED, source_service="booking-worker", actor_id=ACTOR,
        entity_type="reservation", entity_id=row.reservation_id, trace_id=str(trace_id),
        payload={
            "reservation_id": row.reservation_id, "property_id": row.property_id,
            "guest_id": row.guest_id, "host_id": row.host_id, "check_in": row.check_in.isoformat(),
            "check_out": row.check_out.isoformat(), "previous_status": previous.value,
            "cancelled_by": ACTOR, "cancellation_reason": reason,
        },
    )
    stage_booking_event(session, event, row.property_id)
