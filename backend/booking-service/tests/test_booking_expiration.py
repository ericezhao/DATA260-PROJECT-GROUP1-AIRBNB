"""MySQL and Kafka coverage of automatic host hold expiration."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import select, update

from app.database.connection import get_session_factory
from app.kafka.expiration import expire_due
from app.kafka.notifications import notification
from app.kafka.outbox import dispatch_one
from app.main import app
from app.models.reservations import Reservation, StatusHistory, utc_now
from app.services.booking_events import get_booking_publisher
from app.services.status import ReservationStatus as Status
from shared.kafka.envelope import encode_event
from tests.test_booking_api import api, scenario
from tests.test_booking_delivery import delivery, outbox_events

pytestmark = pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="requires migrated MySQL")


def set_pending_entry(lookup, timestamp):
    with get_session_factory().begin() as session:
        session.execute(update(StatusHistory).where(
            StatusHistory.reservation_id == lookup["reservation_id"],
            StatusHistory.new_status == Status.PENDING_HOST,
        ).values(timestamp=timestamp))


def test_deadline_idempotence_hold_release_history_and_socket_payload(delivery):
    sessions = get_session_factory()
    now = utc_now()
    due = delivery.seed(start=3, end=5)
    fresh = delivery.seed(start=6, end=8)
    approved = delivery.seed(start=9, end=11, target=Status.APPROVED)
    set_pending_entry(due, now - timedelta(hours=24))
    set_pending_entry(fresh, now - timedelta(hours=24) + timedelta(microseconds=1))
    set_pending_entry(approved, now - timedelta(hours=25))

    assert expire_due(sessions, now=now, limit=100) == 1
    assert expire_due(sessions, now=now) == 0
    assert delivery.state(due) == (Status.EXPIRED, 0, 3)
    assert delivery.state(fresh) == (Status.PENDING_HOST, 2, 2)
    assert delivery.state(approved) == (Status.APPROVED, 2, 3)
    with sessions() as session:
        row = session.get(Reservation, due["reservation_id"])
        history = session.scalar(select(StatusHistory).where(
            StatusHistory.reservation_id == row.reservation_id, StatusHistory.new_status == Status.EXPIRED,
        ))
        assert history.previous_status == Status.PENDING_HOST
        assert history.reason == "hold_expired" and history.trace_id == row.trace_id

    class Sender:
        def publish_booking(self, event, property_id):
            assert property_id == delivery.property_id
            assert event.event_type == "booking.cancelled"
            assert event.payload["cancellation_reason"] == "hold_expired"
            result = notification(event.event_type, encode_event(event))
            assert result.message["status"] == "expired"
            assert result.message["reservation_id"] == due["reservation_id"]

    assert dispatch_one(sessions, Sender())
    entry, = outbox_events(delivery.property_id)
    assert entry.published_at is not None


@pytest.mark.parametrize("verb", ["approve", "decline", "cancel"])
def test_expiration_competes_with_status_action(delivery, verb):
    app.dependency_overrides.pop(get_booking_publisher)
    sessions = get_session_factory()
    lookup = delivery.seed()
    now = utc_now()
    # Host commands use the wall clock, while the sweep is advanced to the deadline.
    set_pending_entry(lookup, now - timedelta(hours=23))
    barrier = Barrier(2)

    def sweep():
        barrier.wait(5)
        return expire_due(sessions, now=now + timedelta(hours=1))

    def action():
        barrier.wait(5)
        return delivery.post(verb, lookup, role="guest" if verb == "cancel" else "host")

    with ThreadPoolExecutor(max_workers=2) as pool:
        expiration = pool.submit(sweep)
        mutation = pool.submit(action)
        expired, response = expiration.result(timeout=12), mutation.result(timeout=12)
    assert (expired, response.status_code) in {(1, 409), (0, 200)}
    state, holds, history = delivery.state(lookup)
    assert holds == (2 if state == Status.APPROVED else 0)
    assert history == 3 and len(outbox_events(delivery.property_id)) == 1


def test_two_schedulers_do_not_duplicate_expiration(delivery):
    sessions = get_session_factory()
    lookup = delivery.seed()
    now = utc_now()
    set_pending_entry(lookup, now - timedelta(hours=25))
    barrier = Barrier(2)

    def sweep():
        barrier.wait(5)
        return expire_due(sessions, now=now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(sweep) for _ in range(2)]
        assert sorted(task.result(timeout=12) for task in tasks) == [0, 1]
    assert delivery.state(lookup) == (Status.EXPIRED, 0, 3)
    assert len(outbox_events(delivery.property_id)) == 1


def test_late_host_decision_cannot_skip_deadline(delivery):
    lookup = delivery.seed()
    set_pending_entry(lookup, utc_now() - timedelta(hours=24, minutes=1))
    for verb in ("approve", "decline"):
        response = delivery.post(verb, lookup, role="host")
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"
    assert delivery.state(lookup) == (Status.PENDING_HOST, 2, 2)


def test_approval_and_cancellation_observing_same_state_conflict(delivery, monkeypatch):
    from app.database import repository as repo

    app.dependency_overrides.pop(get_booking_publisher)
    lookup = delivery.seed()
    read = repo.get_reservation
    gate = Barrier(2)

    def read_with_gate(session, identifier, *, for_update=False):
        row = read(session, identifier, for_update=for_update)
        if str(identifier) == lookup["reservation_id"] and not for_update:
            assert row.status == Status.PENDING_HOST
            gate.wait(5)
        return row

    monkeypatch.setattr(repo, "get_reservation", read_with_gate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(delivery.post, "approve", lookup, role="host")
        second = pool.submit(delivery.post, "cancel", lookup)
        assert sorted(f.result(timeout=12).status_code for f in (first, second)) == [200, 409]
    state, holds, history = delivery.state(lookup)
    assert holds == (2 if state == Status.APPROVED else 0)
    assert history == 3 and len(outbox_events(delivery.property_id)) == 1
