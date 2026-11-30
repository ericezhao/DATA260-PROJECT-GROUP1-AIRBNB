"""Exercises the migrated MySQL schema. Test transactions always roll back."""

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.database import repository as repo
from app.database.connection import get_mysql_engine, get_session_factory
from app.models.reservations import ReservationNight, utc_now
from app.schemas.reservations import BookingRequest, ReservationDetails
from app.services.status import ReservationStatus as Status

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="requires migrated MySQL"),
]


@pytest.fixture
def session():
    with get_session_factory()() as db:
        try:
            yield db
        finally:
            db.rollback()


@pytest.fixture
def booking():
    today = datetime.now(timezone.utc).date()
    return BookingRequest(
        property_id=uuid4().int % (2**62) + 1,
        check_in=today, check_out=today + timedelta(days=2), guest_count=1,
    )


def start(session, booking, trace_id):
    reservation_id = uuid4()
    repo.create_processing_request(
        session, reservation_id, booking, guest_id=booking.property_id,
        actor_id=f"guest:{booking.property_id}", trace_id=trace_id,
    )
    return reservation_id


def finalize(session, reservation_id, trace_id):
    return repo.create_reservation_from_worker(
        session, reservation_id, host_id=42, nightly_price=Decimal("150.10"),
        cleaning_fee=Decimal("20.00"), actor_id="service:booking", trace_id=trace_id,
    )


def test_insert_history_listing_and_rollback(session, booking):
    trace_id = uuid4()
    reservation_id = start(session, booking, trace_id)
    request = repo.get_reservation(session, reservation_id)
    assert request.status == Status.PROCESSING and request.total is None
    assert repo.list_guest_reservations(session, booking.property_id) == ([request], 1)
    persisted = finalize(session, reservation_id, trace_id)
    assert persisted.reservation_id == str(reservation_id)
    assert repo.list_property_reservations(session, booking.property_id, host_id=42) == ([persisted], 1)
    assert repo.list_property_reservations(session, booking.property_id, host_id=43) == ([], 0)
    details = ReservationDetails.model_validate(persisted).model_dump(mode="json")
    assert details["total"] == "350.22" and details["booking_datetime"].endswith("Z")
    history = repo.list_status_history(session, reservation_id)
    assert [(entry.previous_status, entry.new_status) for entry in history] == [
        (None, Status.PROCESSING), (Status.PROCESSING, Status.PENDING_HOST),
    ]
    assert all(entry.trace_id == str(trace_id) for entry in history)
    session.rollback()
    assert repo.get_reservation(session, reservation_id) is None
    assert repo.list_status_history(session, reservation_id) == []
    assert not repo.has_date_conflict(session, booking.property_id, booking.check_in, booking.check_out)


def test_exclusive_checkout_overlap_and_release(session, booking):
    trace_id = uuid4()
    first = start(session, booking, trace_id)
    finalize(session, first, trace_id)
    nights = session.scalars(select(ReservationNight.night_date).where(
        ReservationNight.reservation_id == str(first),
    ).order_by(ReservationNight.night_date)).all()
    assert nights == [booking.check_in, booking.check_in + timedelta(days=1)]
    assert not repo.has_date_conflict(
        session, booking.property_id, booking.check_out, booking.check_out + timedelta(days=1),
    )

    second = start(session, booking, trace_id)
    with pytest.raises(repo.NightConflict):
        finalize(session, second, trace_id)
    assert repo.get_reservation(session, second).status == Status.PROCESSING
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(ReservationNight(
            reservation_id=str(second), property_id=booking.property_id, night_date=booking.check_in,
        ))
        session.flush()

    args = {"actor_id": "host:42", "trace_id": trace_id}
    repo.change_reservation_status(session, first, Status.APPROVED, **args)
    assert repo.has_date_conflict(session, booking.property_id, booking.check_in, booking.check_out)
    cancelled = repo.change_reservation_status(session, first, Status.CANCELLED, reason="changed plans", **args)
    assert cancelled.cancelled_by == "host:42"
    assert repo.list_status_history(session, first)[-1].reason == "changed plans"
    assert not repo.has_date_conflict(session, booking.property_id, booking.check_in, booking.check_out)
    assert finalize(session, second, trace_id).status == Status.PENDING_HOST


def test_property_lock_serializes_independent_transactions(session, booking):
    repo.acquire_property_lock(session, booking.property_id)
    with get_session_factory()() as other:
        original = other.scalar(text("SELECT @@innodb_lock_wait_timeout"))
        try:
            other.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
            with pytest.raises(OperationalError) as error:
                repo.acquire_property_lock(other, booking.property_id)
            assert error.value.orig.args[0] == 1205
            other.rollback()
            session.rollback()
            assert repo.acquire_property_lock(other, booking.property_id).property_id == booking.property_id
        finally:
            other.rollback()
            other.execute(text("SET SESSION innodb_lock_wait_timeout = :timeout"), {"timeout": original})


def test_http_idempotency_uniqueness_expiry_and_reuse(session):
    key = str(uuid4())
    data = {"actor_id": "guest:123", "request_hash": "e" * 64,
            "http_status": 202, "response_body": {"status": "processing"}}
    stored = repo.store_idempotency_record(session, key, **data)
    assert stored.expires_at - stored.created_at == timedelta(hours=24)
    assert repo.get_idempotency_record(session, key).response_body == data["response_body"]
    with pytest.raises(IntegrityError), session.begin_nested():
        repo.store_idempotency_record(session, key, **{**data, "actor_id": "guest:124"})
    stored.expires_at = utc_now() - timedelta(seconds=1)
    session.flush()
    assert repo.get_idempotency_record(session, key) is None
    repo.store_idempotency_record(session, key, **data)
    assert repo.get_idempotency_record(session, key) is not None


def test_kafka_duplicate_scope_and_rollback(session):
    key = str(uuid4())
    assert not repo.already_processed(session, "booking-worker", key)
    repo.mark_processed(session, "booking-worker", key)
    assert repo.already_processed(session, "booking-worker", key)
    with pytest.raises(IntegrityError), session.begin_nested():
        repo.mark_processed(session, "booking-worker", key)
    repo.mark_processed(session, "booking-other", key)
    session.rollback()
    assert not repo.already_processed(session, "booking-worker", key)
    assert not repo.already_processed(session, "booking-other", key)


def test_migration_constraints():
    schema = inspect(get_mysql_engine())
    assert {tuple(item["column_names"]) for item in schema.get_indexes("reservations")} >= {
        ("guest_id",), ("property_id",), ("host_id",), ("status",), ("check_in",), ("check_out",),
    }
    assert ("property_id", "night_date") in {
        tuple(item["column_names"]) for item in schema.get_unique_constraints("reservation_nights")
    }
    assert ("reservation_id", "timestamp") in {
        tuple(item["column_names"]) for item in schema.get_indexes("reservation_status_history")
    }
    assert schema.get_pk_constraint("property_locks")["constrained_columns"] == ["property_id"]
    assert schema.get_pk_constraint("idempotency_keys")["constrained_columns"] == ["idempotency_key"]
    assert schema.get_pk_constraint("booking_processed_events")["constrained_columns"] == [
        "consumer_group", "idempotency_key",
    ]
