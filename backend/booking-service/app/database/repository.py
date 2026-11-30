"""Booking persistence. The caller commits or rolls back the whole use case."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func, literal, insert as sql_insert, select, text
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session

from app.models.reservations import (
    IdempotencyKey, ProcessedEvent, PropertyLock, Reservation, ReservationNight, StatusHistory, utc_now,
)
from app.schemas.reservations import BookingRequestBody
from app.services.pricing import calculate_price, night_count, stay_nights
from app.services.status import (
    ReservationStatus, holds_nights, must_release_nights, validate_transition,
)
from shared.kafka.idempotency import mysql_already_processed, mysql_mark_processed


HOST_DECISION_WINDOW = timedelta(hours=24)


class NightConflict(ValueError):
    """At least one requested property night is already held."""


def get_reservation(session: Session, reservation_id: UUID, *, for_update: bool = False) -> Reservation | None:
    query = select(Reservation).where(Reservation.reservation_id == str(reservation_id))
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def _list_reservations(session, owner_filter, page, page_size, status, *, order=None) -> tuple[list[Reservation], int]:
    filters = [owner_filter]
    if status is not None:
        filters.append(Reservation.status == status)
    total = session.scalar(select(func.count()).select_from(Reservation).where(*filters))
    offset = (page - 1) * page_size
    if offset >= total:
        return [], total
    query = (
        select(Reservation).where(*filters)
        .order_by(*(order or (Reservation.booking_datetime.desc(), Reservation.reservation_id.desc())))
        .offset(offset).limit(page_size)
    )
    return list(session.scalars(query)), total


def list_guest_reservations(
    session: Session, guest_id: int, *, page: int = 1, page_size: int = 20,
    status: ReservationStatus | None = None,
) -> tuple[list[Reservation], int]:
    return _list_reservations(session, Reservation.guest_id == guest_id, page, page_size, status)


def list_property_reservations(
    session: Session, property_id: int, *, host_id: int | None = None,
    page: int = 1, page_size: int = 20, status: ReservationStatus | None = None,
    statuses: list[ReservationStatus] | None = None, date_from: date | None = None,
    date_to: date | None = None, by_check_in: bool = False,
) -> tuple[list[Reservation], int]:
    owner_filter = Reservation.property_id == property_id
    if host_id is not None:
        owner_filter &= Reservation.host_id == host_id
    if statuses:
        owner_filter &= Reservation.status.in_(statuses)
    if date_from is not None:
        owner_filter &= Reservation.check_in >= date_from
    if date_to is not None:
        owner_filter &= Reservation.check_in <= date_to
    order = (Reservation.check_in.asc(), Reservation.reservation_id.asc()) if by_check_in else None
    return _list_reservations(session, owner_filter, page, page_size, status, order=order)


def record_status_history(
    session: Session, reservation: Reservation, previous: ReservationStatus | None,
    target: ReservationStatus, *, actor_id: str, trace_id: UUID, reason: str | None = None,
) -> StatusHistory:
    validate_transition(previous, target)
    entry = StatusHistory(
        reservation_id=reservation.reservation_id, previous_status=previous,
        new_status=target, actor_id=actor_id, trace_id=str(trace_id), reason=reason,
    )
    session.add(entry)
    return entry


def list_status_history(session: Session, reservation_id: UUID) -> list[StatusHistory]:
    query = (
        select(StatusHistory).where(StatusHistory.reservation_id == str(reservation_id))
        .order_by(StatusHistory.timestamp, StatusHistory.id)
    )
    return list(session.scalars(query))


def create_processing_request(
    session: Session, reservation_id: UUID, request: BookingRequestBody, *,
    guest_id: int, actor_id: str, trace_id: UUID, accepted_at: datetime | None = None,
) -> Reservation:
    reservation = Reservation(
        reservation_id=str(reservation_id), guest_id=guest_id, trace_id=str(trace_id),
        status=ReservationStatus.PROCESSING, **request.model_dump(),
    )
    if accepted_at is not None:
        reservation.booking_datetime = accepted_at.astimezone(timezone.utc).replace(tzinfo=None)
    session.add(reservation)
    session.flush()
    initial = record_status_history(
        session, reservation, None, ReservationStatus.PROCESSING, actor_id=actor_id, trace_id=trace_id,
    )
    if accepted_at is not None:
        initial.timestamp = reservation.booking_datetime
    return reservation


def acquire_property_lock(session: Session, property_id: int) -> PropertyLock:
    """Ensure the lock row exists and take an exclusive lock until transaction end."""
    statement = insert(PropertyLock).values(property_id=property_id, created_at=utc_now())
    session.execute(statement.on_duplicate_key_update(property_id=statement.inserted.property_id))
    query = select(PropertyLock).where(PropertyLock.property_id == property_id).with_for_update()
    return session.scalars(query).one()


def lock_property_availability(session: Session, property_id: int) -> bool:
    """Share the listing row with readers and exclude Property availability updates."""
    return session.scalar(text(
        "SELECT property_id FROM properties WHERE property_id = :property_id FOR SHARE"
    ), {"property_id": property_id}) is not None


def has_host_block(session: Session, property_id: int, check_in: date, check_out: date) -> bool:
    """Read host blocks at READ COMMITTED while holding the shared listing lock."""
    return session.scalar(text(
        "SELECT 1 FROM availability_blocks "
        "WHERE property_id = :property_id AND source = 'host' "
        "AND start_date < :check_out AND end_date > :check_in LIMIT 1"
    ), {"property_id": property_id, "check_in": check_in, "check_out": check_out}) is not None


def has_date_conflict(
    session: Session, property_id: int, check_in: date, check_out: date, *, for_update: bool = False,
) -> bool:
    night_count(check_in, check_out)
    query = select(ReservationNight.night_date).where(
        ReservationNight.property_id == property_id,
        ReservationNight.night_date >= check_in,
        ReservationNight.night_date < check_out,
    ).limit(1)
    if for_update:
        # A current read sees holds committed while this transaction waited for the property lock.
        query = query.with_for_update()
    return session.scalar(query) is not None


def create_nightly_holds(session: Session, reservation: Reservation) -> None:
    """Insert holds while the caller owns the reservation and property locks."""
    if not holds_nights(reservation.status):
        raise ValueError("Reservation status cannot hold nights")
    session.add_all(
        ReservationNight(
            reservation_id=reservation.reservation_id, property_id=reservation.property_id, night_date=night,
        )
        for night in stay_nights(reservation.check_in, reservation.check_out)
    )
    session.flush()


def release_nightly_holds(session: Session, reservation_id: UUID) -> None:
    session.execute(delete(ReservationNight).where(ReservationNight.reservation_id == str(reservation_id)))


def create_reservation_from_worker(
    session: Session, reservation_id: UUID, *, host_id: int, nightly_price: Decimal,
    cleaning_fee: Decimal, actor_id: str, trace_id: UUID, property_locked: bool = False,
    night_conflict_for_update: bool = True,
) -> Reservation:
    """Finalize the processing record under lock, retaining its UUID and original request."""
    reservation = _require_locked_reservation(session, reservation_id)
    previous = reservation.status
    target = ReservationStatus.PENDING_HOST
    validate_transition(previous, target)

    price = calculate_price(reservation.check_in, reservation.check_out, nightly_price, cleaning_fee)
    if not property_locked:
        acquire_property_lock(session, reservation.property_id)
    if has_date_conflict(
        session, reservation.property_id, reservation.check_in, reservation.check_out,
        for_update=night_conflict_for_update,
    ):
        raise NightConflict("The property already has an active hold during this stay")

    reservation.host_id = host_id
    for field in ("nightly_price", "cleaning_fee", "subtotal", "service_fee", "total", "currency"):
        setattr(reservation, field, price[field])
    reservation.status = target
    create_nightly_holds(session, reservation)
    record_status_history(session, reservation, previous, target, actor_id=actor_id, trace_id=trace_id)
    return reservation


def _require_locked_reservation(session: Session, reservation_id: UUID) -> Reservation:
    reservation = get_reservation(session, reservation_id, for_update=True)
    if reservation is None:
        raise LookupError(f"Reservation {reservation_id} was not found")
    return reservation


def change_reservation_status(
    session: Session, reservation_id: UUID, target: ReservationStatus, *,
    actor_id: str, trace_id: UUID, reason: str | None = None,
) -> Reservation:
    reservation = _require_locked_reservation(session, reservation_id)
    previous = reservation.status
    release = must_release_nights(previous, target)
    if target == ReservationStatus.PENDING_HOST:
        raise ValueError("Finalize the reservation with host and price data to create nightly holds")
    if release:
        acquire_property_lock(session, reservation.property_id)
        release_nightly_holds(session, reservation_id)
    reservation.status = target
    if target == ReservationStatus.CANCELLED:
        reservation.cancellation_reason = reason
        reservation.cancelled_by = actor_id
    record_status_history(session, reservation, previous, target, actor_id=actor_id, trace_id=trace_id, reason=reason)
    return reservation


def get_idempotency_record(
    session: Session, key: str, *, for_update: bool = False,
) -> IdempotencyKey | None:
    query = select(IdempotencyKey).where(
        IdempotencyKey.idempotency_key == key, IdempotencyKey.expires_at > utc_now(),
    )
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def store_idempotency_record(
    session: Session, key: str, *, actor_id: str, request_hash: str,
    http_status: int, response_body: dict,
) -> IdempotencyKey:
    """Allow expired key reuse. A live duplicate raises IntegrityError."""
    now = utc_now()
    session.execute(delete(IdempotencyKey).where(
        IdempotencyKey.idempotency_key == key, IdempotencyKey.expires_at <= now,
    ))
    session.execute(sql_insert(IdempotencyKey.__table__).values(
        idempotency_key=key, actor_id=actor_id, request_hash=request_hash,
        http_status=http_status, response_body=response_body, created_at=now,
        expires_at=now + timedelta(hours=24),
    ))
    return session.scalars(select(IdempotencyKey).where(IdempotencyKey.idempotency_key == key)).one()


def purge_expired_idempotency_records(session: Session) -> int:
    return session.execute(delete(IdempotencyKey).where(IdempotencyKey.expires_at <= utc_now())).rowcount


def already_processed(session: Session, consumer_group: str, idempotency_key: str) -> bool:
    return mysql_already_processed(session.connection(), ProcessedEvent.__tablename__, consumer_group, idempotency_key)


def mark_processed(session: Session, consumer_group: str, idempotency_key: str) -> None:
    mysql_mark_processed(session.connection(), ProcessedEvent.__tablename__, consumer_group, idempotency_key)


def claim_http_key(session: Session, key: str, actor_id: str, request_hash: str) -> IdempotencyKey:
    """Serialize the operation on its primary key, including a concurrent first use."""
    now = utc_now()
    table = IdempotencyKey.__table__
    statement = insert(table).values(
        idempotency_key=key, actor_id=actor_id, request_hash=request_hash, http_status=0,
        response_body={}, created_at=now, expires_at=now + timedelta(hours=24),
    )
    session.execute(statement.on_duplicate_key_update(idempotency_key=table.c.idempotency_key))
    query = select(IdempotencyKey).where(IdempotencyKey.idempotency_key == key).with_for_update()
    record = session.scalars(query.execution_options(populate_existing=True)).one()
    if record.expires_at <= utc_now():
        record.actor_id = actor_id
        record.request_hash = request_hash
        record.http_status = 0
        record.response_body = {}
    return record


def complete_http_key(record: IdempotencyKey, status: int, response: dict) -> None:
    record.created_at = utc_now()
    record.expires_at = record.created_at + timedelta(hours=24)
    record.http_status = status
    record.response_body = response


def _processing_requests():
    processing_id = IdempotencyKey.response_body["processing"]["reservation_id"].as_string()
    return select(IdempotencyKey).where(
        IdempotencyKey.http_status == 202, IdempotencyKey.expires_at > utc_now(),
        processing_id.is_not(None),
        ~select(Reservation.reservation_id).where(Reservation.reservation_id == processing_id).exists(),
    )


def list_accepted_processing_requests(session: Session, kind: str, entity_id: int) -> list[dict]:
    processing = IdempotencyKey.response_body["processing"]
    owner = processing["guest_id"] if kind == "guest" else processing["property"]["property_id"]
    records = session.scalars(_processing_requests().where(owner.as_integer() == entity_id))
    return sorted(
        (record.response_body["processing"] for record in records), key=lambda item: item["reservation_id"],
    )


def get_processing_request(
    session: Session, reservation_id: UUID, *, include_materialized: bool = False,
) -> dict | None:
    query = (
        select(IdempotencyKey).where(IdempotencyKey.http_status == 202)
        if include_materialized else _processing_requests()
    ).where(
        IdempotencyKey.response_body["processing"]["reservation_id"].as_string() == str(reservation_id),
    )
    record = session.scalar(query)
    return record.response_body["processing"] if record else None


def page_guest_bookings(
    session: Session, guest_id: int, *, scope: str, page: int, page_size: int, today: date,
) -> tuple[list[Reservation | dict], int]:
    reservations = select(
        Reservation.reservation_id.label("identifier"), Reservation.booking_datetime.label("booked_at"),
        literal(None).label("processing_key"),
    ).where(Reservation.guest_id == guest_id)
    if scope == "upcoming":
        reservations = reservations.where(
            Reservation.status.in_([ReservationStatus.PENDING_HOST, ReservationStatus.APPROVED]),
            Reservation.check_in >= today,
        )
    elif scope == "past":
        reservations = reservations.where(Reservation.status == ReservationStatus.APPROVED, Reservation.check_out < today)
    elif scope == "cancelled":
        reservations = reservations.where(Reservation.status.in_([
            ReservationStatus.CANCELLED, ReservationStatus.DECLINED,
            ReservationStatus.REJECTED, ReservationStatus.EXPIRED,
        ]))

    if scope == "all":
        processing = _processing_requests().where(IdempotencyKey.actor_id == f"guest:{guest_id}")
        processing = processing.with_only_columns(
            IdempotencyKey.response_body["processing"]["reservation_id"].as_string(),
            IdempotencyKey.created_at, IdempotencyKey.idempotency_key,
        )
        items = reservations.union_all(processing).subquery()
    else:
        items = reservations.subquery()

    total = session.scalar(select(func.count()).select_from(items))
    offset = (page - 1) * page_size
    if offset >= total:
        return [], total
    result = session.execute(
        select(items).order_by(items.c.booked_at.desc(), items.c.identifier.desc())
        .offset(offset).limit(page_size)
    ).all()
    reservation_ids = [row.identifier for row in result if row.processing_key is None]
    processing_keys = [row.processing_key for row in result if row.processing_key is not None]
    stored = {row.reservation_id: row for row in session.scalars(
        select(Reservation).where(Reservation.reservation_id.in_(reservation_ids)),
    )}
    accepted = {row.idempotency_key: row.response_body["processing"] for row in session.scalars(
        select(IdempotencyKey).where(IdempotencyKey.idempotency_key.in_(processing_keys)),
    )}
    return [
        stored[row.identifier] if row.processing_key is None else accepted[row.processing_key]
        for row in result
    ], total


def _due_history(now: datetime):
    return select(StatusHistory.id).where(
        StatusHistory.reservation_id == Reservation.reservation_id,
        StatusHistory.new_status == ReservationStatus.PENDING_HOST,
        StatusHistory.timestamp <= now - HOST_DECISION_WINDOW,
    ).exists()


def host_deadline_due(session: Session, reservation_id: str, now: datetime) -> bool:
    return session.scalar(select(Reservation.reservation_id).where(
        Reservation.reservation_id == reservation_id, _due_history(now),
    )) is not None


def overdue_hold_ids(session: Session, now: datetime, limit: int) -> list[str]:
    return list(session.scalars(select(Reservation.reservation_id).where(
        Reservation.status == ReservationStatus.PENDING_HOST, _due_history(now),
    ).order_by(Reservation.updated_at, Reservation.reservation_id).limit(limit)))
