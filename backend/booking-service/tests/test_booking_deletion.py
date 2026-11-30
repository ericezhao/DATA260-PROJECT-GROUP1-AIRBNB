"""Booking deletion contract and isolated MySQL transaction tests."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest
from kafka import KafkaConsumer, TopicPartition
from kafka.errors import KafkaTimeoutError
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.database import repository as repo
from app.database.connection import get_session_factory
from app.kafka import deletion
from app.kafka.deletion import DeletionWorker, validate_deletion
from app.kafka.notifications import notification
from app.kafka.outbox import dispatch_one
from app.kafka.worker import BookingWorker
from app.models.deletion import DeletionFence
from app.models.reservations import utc_now
from app.services.booking_events import BookingKafkaProducer
from app.services.status import ReservationStatus as Status
from shared.kafka.consumer import PermanentError, TransientError, run_consumer
from shared.kafka.envelope import EventEnvelope, decode_event, encode_event, new_event
from tests.test_booking_api import booking_body, response_error
from tests.test_booking_delivery import (
    WorkerProperty, api, delivery, kafka, mysql, outbox_events, scenario, worker_events,
)


def deleted(kind, entity_id, host_id=None):
    payload = {
        f"{kind}_id": entity_id,
        "deleted_datetime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if kind == "property":
        payload["host_id"] = host_id
    return new_event(
        f"{kind}.deleted", source_service="user-service" if kind == "guest" else "property-service",
        actor_id=f"guest:{entity_id}" if kind == "guest" else f"host:{host_id}",
        entity_type=kind, entity_id=str(entity_id), payload=payload,
    )


@pytest.mark.parametrize("kind", ["guest", "property"])
@pytest.mark.parametrize("mutation", ["source", "actor", "key", "entity", "schema", "id", "date", "extra", "trace"])
def test_reject_malformed_or_misattributed_deletion(kind, mutation):
    event = deleted(kind, 12, 42)
    assert validate_deletion(event)[:3] == (kind, 12, 42 if kind == "property" else None)
    match mutation:
        case "source":
            event.source_service = "booking-service"
        case "actor":
            event.actor_id = "host:41"
        case "key":
            event.idempotency_key += ":2"
        case "entity":
            event.entity.entity_id = "13"
        case "schema":
            event.schema_version = 2
        case "id":
            event.payload[f"{kind}_id"] = True
        case "date":
            event.payload["deleted_datetime"] = "yesterday"
        case "extra":
            event.payload["email"] = "unexpected"
        case "trace":
            event.trace_id = "not-a-uuid"
    with pytest.raises(PermanentError, match="producer identity"):
        DeletionWorker(None)(event)


def envelopes(property_id, topic="booking.cancelled"):
    return [
        EventEnvelope.model_validate(row.envelope) for row in outbox_events(property_id)
        if row.envelope["event_type"] == topic
    ]


@mysql
def test_guest_cleanup_releases_multiple_stays_and_preserves_history(delivery):
    pending = delivery.seed()
    approved = delivery.seed(start=5, end=7, target=Status.APPROVED)
    past = delivery.seed(start=-4, end=-2, target=Status.APPROVED)
    current = delivery.seed(start=0, end=2, target=Status.APPROVED)
    manual = delivery.seed(start=7, end=9, target=Status.CANCELLED)
    expired = delivery.seed(start=9, end=11, target=Status.EXPIRED)
    unrelated = delivery.seed(start=12, end=14, guest=delivery.guest_id + 4)
    sessions = get_session_factory()
    with sessions.begin() as session:
        repo.get_reservation(session, UUID(pending["reservation_id"])).guest_message = "Private note"
    event = deleted("guest", delivery.guest_id)
    DeletionWorker(sessions)(event)
    # A new handler represents a restart after committing before acknowledgment.
    DeletionWorker(sessions)(event)
    DeletionWorker(sessions)(deleted("guest", delivery.guest_id))
    assert delivery.state(pending) == (Status.CANCELLED, 0, 3)
    assert delivery.state(approved) == (Status.CANCELLED, 0, 4)
    assert delivery.state(past) == delivery.state(current) == (Status.APPROVED, 2, 3)
    assert delivery.state(manual) == (Status.CANCELLED, 0, 3)
    assert delivery.state(expired) == (Status.EXPIRED, 0, 3)
    assert delivery.state(unrelated) == (Status.PENDING_HOST, 2, 2)
    outcomes = {item.payload["reservation_id"]: item for item in envelopes(delivery.property_id)}
    assert set(outcomes) == {pending["reservation_id"], approved["reservation_id"]}
    for lookup, previous in [(pending, "pending_host"), (approved, "approved")]:
        outcome = outcomes[lookup["reservation_id"]]
        row = delivery.post("get", lookup, role="host").json()["data"]
        assert row["guest_message"] is None and row["cancellation_reason"] == "guest_account_deleted"
        assert outcome.trace_id == event.trace_id
        assert outcome.payload == {
            **lookup, "property_id": delivery.property_id, "guest_id": delivery.guest_id,
            "host_id": delivery.host_id, "check_in": row["check_in"], "check_out": row["check_out"],
            "cancelled_by": "service:booking-worker", "cancellation_reason": "guest_account_deleted",
            "previous_status": previous,
        }
        with sessions() as session:
            history = repo.list_status_history(session, UUID(lookup["reservation_id"]))
            assert history[-1].reason == "guest_account_deleted"
            assert history[-1].trace_id == event.trace_id
    trips = delivery.post("byGuest", {"scope": "cancelled"}).json()["data"]
    assert pending["reservation_id"] in {item["reservation_id"] for item in trips["items"]}
    response_error(delivery.post("request", booking_body(delivery.property_id)), 403, "GUEST_ACCOUNT_DELETED")


@mysql
def test_property_cleanup_preserves_approved_and_authorizes_former_host(delivery):
    pending = delivery.seed()
    approved = delivery.seed(start=6, end=8, target=Status.APPROVED)
    event = deleted("property", delivery.property_id, delivery.host_id)
    worker = DeletionWorker(get_session_factory())
    worker(event)
    worker(event)
    delivery.property.missing = True
    assert delivery.state(pending) == (Status.CANCELLED, 0, 3)
    assert delivery.state(approved) == (Status.APPROVED, 2, 3)
    outcome, = envelopes(delivery.property_id)
    assert outcome.payload["cancellation_reason"] == "property_deleted"
    assert delivery.post("get", pending, role="host").status_code == 200
    response_error(delivery.post("get", pending, role="host", other=True), 403, "NOT_RESERVATION_PARTY")
    listing = {"property_id": delivery.property_id, "status": ["cancelled"]}
    results = delivery.post("byProperty", listing, role="host").json()["data"]
    assert [item["reservation_id"] for item in results["items"]] == [pending["reservation_id"]]
    response_error(delivery.post("byProperty", listing, role="host", other=True), 403, "NOT_PROPERTY_HOST")
    response_error(delivery.post("request", booking_body(delivery.property_id)), 404, "PROPERTY_NOT_FOUND")


@mysql
@pytest.mark.parametrize("kind", ["guest", "property"])
def test_accepted_processing_request_is_cancelled_before_worker_delivery(delivery, kind):
    accepted = delivery.post("request", booking_body(delivery.property_id))
    assert accepted.status_code == 202
    lookup = {"reservation_id": accepted.json()["data"]["reservation_id"]}
    request, _ = delivery.publisher.events[0]
    entity_id = delivery.guest_id if kind == "guest" else delivery.property_id
    DeletionWorker(get_session_factory())(deleted(kind, entity_id, delivery.host_id))
    assert delivery.state(lookup) == (Status.CANCELLED, 0, 2)
    worker = BookingWorker(get_session_factory(), None)
    worker(request)
    worker(request)
    assert delivery.state(lookup) == (Status.CANCELLED, 0, 2)
    outcome, = envelopes(delivery.property_id)
    assert outcome.payload["host_id"] == delivery.host_id
    notice = notification(outcome.event_type, encode_event(outcome))
    assert notice.host_id == delivery.host_id and notice.guest_id == delivery.guest_id
    assert notice.message["status"] == "cancelled" and notice.message["previous_status"] == "processing"


@mysql
@pytest.mark.parametrize("kind", ["guest", "property"])
def test_deletion_prevents_delayed_receipted_requests_with_no_http_snapshot(delivery, worker_events, kind):
    request = worker_events()
    lookup = {"reservation_id": request.entity.entity_id}
    identifier = delivery.guest_id if kind == "guest" else delivery.property_id
    DeletionWorker(get_session_factory())(deleted(kind, identifier, delivery.host_id))
    BookingWorker(get_session_factory(), None)(request)
    assert delivery.state(lookup) == (Status.CANCELLED, 0, 2)
    outcome, = envelopes(delivery.property_id)
    assert outcome.payload["previous_status"] == "processing"
    assert outcome.payload["host_id"] == (delivery.host_id if kind == "property" else None)


@mysql
def test_rollback_during_second_cancellation_and_retry_outbox(delivery, monkeypatch):
    stays = [delivery.seed(), delivery.seed(start=6, end=8)]
    sessions = get_session_factory()
    event = deleted("guest", delivery.guest_id)
    original = deletion.cancel_for_deletion
    calls = []

    def fail_after_mutation(*args, **kwargs):
        original(*args, **kwargs)
        calls.append(1)
        if len(calls) == 2:
            raise OperationalError(None, None, RuntimeError("injected interruption before commit"))

    with monkeypatch.context() as patch:
        patch.setattr(deletion, "cancel_for_deletion", fail_after_mutation)
        with pytest.raises(TransientError):
            DeletionWorker(sessions)(event)
    assert all(delivery.state(stay) == (Status.PENDING_HOST, 2, 2) for stay in stays)
    assert not envelopes(delivery.property_id)
    with sessions() as session:
        assert session.get(DeletionFence, ("guest", delivery.guest_id)) is None
    DeletionWorker(sessions)(event)
    DeletionWorker(sessions)(event)
    assert all(delivery.state(stay) == (Status.CANCELLED, 0, 3) for stay in stays)
    seen = []

    class Sender:
        def publish_booking(self, envelope, property_id):
            assert property_id == delivery.property_id
            seen.append(envelope.event_id)
            if len(seen) == 1:
                raise KafkaTimeoutError("injected broker outage")

    assert dispatch_one(sessions, Sender())
    rows = outbox_events(delivery.property_id)
    assert len(rows) == 2 and rows[0].attempts == 1 and rows[0].published_at is None
    with sessions.begin() as session:
        session.merge(rows[0]).next_attempt_at = utc_now()
    assert dispatch_one(sessions, Sender())
    assert dispatch_one(sessions, Sender())
    assert seen[0] == seen[1] != seen[2]
    assert all(row.published_at is not None for row in outbox_events(delivery.property_id))


@mysql
def test_cleanup_waits_for_worker_and_releases_just_committed_hold(delivery, worker_events):
    request = worker_events()
    lookup = {"reservation_id": request.entity.entity_id}
    checking, release, deleting = Event(), Event(), Event()

    class BlockingProperty(WorkerProperty):
        def get(self, *args, **kwargs):
            checking.set()
            assert release.wait(10)
            return super().get(*args, **kwargs)

    sessions = get_session_factory()
    event = deleted("property", delivery.property_id, delivery.host_id)

    def cleanup():
        deleting.set()
        DeletionWorker(sessions)(event)

    with ThreadPoolExecutor(max_workers=2) as pool:
        processing = pool.submit(BookingWorker(sessions, BlockingProperty(delivery.property)), request)
        try:
            assert checking.wait(10)
            closing = pool.submit(cleanup)
            assert deleting.wait(10)
        finally:
            release.set()
        processing.result(timeout=10)
        closing.result(timeout=10)
    assert delivery.state(lookup) == (Status.CANCELLED, 0, 3)
    assert envelopes(delivery.property_id)[0].payload["previous_status"] == "pending_host"


@mysql
def test_guest_cleanup_rechecks_after_concurrent_host_approval(delivery):
    lookup = delivery.seed()
    sessions = get_session_factory()
    event = deleted("guest", delivery.guest_id)
    deleting = Event()

    def cleanup():
        deleting.set()
        DeletionWorker(sessions)(event)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with sessions.begin() as session:
            repo.change_reservation_status(
                session, UUID(lookup["reservation_id"]), Status.APPROVED, trace_id=uuid4(),
                actor_id=f"host:{delivery.host_id}",
            )
            deletion_result = pool.submit(cleanup)
            assert deleting.wait(10)
        deletion_result.result(timeout=10)
    assert delivery.state(lookup) == (Status.CANCELLED, 0, 4)
    assert envelopes(delivery.property_id)[0].payload["previous_status"] == "approved"


@mysql
@kafka
@pytest.mark.parametrize("kind", ["guest", "property"])
def test_real_kafka_replay_and_cancellation_partition(delivery, kind):
    lookup = delivery.seed()
    identifier = delivery.guest_id if kind == "guest" else delivery.property_id
    event = deleted(kind, identifier, delivery.host_id)
    sessions = get_session_factory()
    bootstrap = settings.kafka_bootstrap_servers
    producer = BookingKafkaProducer("booking-deletion-regression")
    broker = KafkaConsumer(bootstrap_servers=bootstrap, enable_auto_commit=False, group_id=None)
    cancellation_topic = "booking.cancelled"
    stop = Event()
    replayed = Event()
    cleanup = DeletionWorker(sessions)
    accepted = []

    def handle(envelope):
        if envelope.event_id != event.event_id:
            return
        cleanup(envelope)
        accepted.append(envelope.event_id)
        if len(accepted) == 2:
            replayed.set()

    try:
        partitions = [TopicPartition(cancellation_topic, index) for index in broker.partitions_for_topic(cancellation_topic)]
        broker.assign(partitions)
        broker.seek_to_end(*partitions)
        for partition in partitions:
            broker.position(partition)

        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(
                run_consumer, [event.event_type], f"test-booking-{kind}-cleanup-{uuid4()}",
                handle, bootstrap_servers=bootstrap, client_id="test-booking-deletion", stop_event=stop,
            )
            try:
                producer.publish(event.event_type, event, key=str(identifier))
                producer.publish(event.event_type, event, key=str(identifier))
                assert replayed.wait(15)
            finally:
                stop.set()
            task.result(timeout=10)

        assert delivery.state(lookup) == (Status.CANCELLED, 0, 3)
        outcome, = envelopes(delivery.property_id)
        assert dispatch_one(sessions, producer)
        deadline = monotonic() + 10
        while monotonic() < deadline:
            for records in broker.poll(timeout_ms=300).values():
                for record in records:
                    if decode_event(record.value).event_id == outcome.event_id:
                        assert record.key == str(delivery.property_id).encode()
                        return
        pytest.fail("The cancellation outbox event did not reach Kafka")
    finally:
        broker.close()
        producer.close()


@mysql
def test_guest_deletion_uses_durable_host_after_http_rollback(delivery, monkeypatch):
    def fail_commit(*_args):
        raise OperationalError(None, None, RuntimeError("injected HTTP failure after broker acceptance"))

    with monkeypatch.context() as patch:
        patch.setattr(repo, "complete_http_key", fail_commit)
        response_error(delivery.post("request", booking_body(delivery.property_id)), 503, "SERVICE_UNAVAILABLE")

    request, _ = delivery.publisher.events[0]
    lookup = {"reservation_id": request.entity.entity_id}
    sessions = get_session_factory()
    DeletionWorker(sessions)(deleted("guest", delivery.guest_id))
    assert delivery.state(lookup) == (None, 0, 0)
    BookingWorker(sessions, None)(request)
    assert delivery.state(lookup) == (Status.CANCELLED, 0, 2)
    outcome, = envelopes(delivery.property_id)
    assert outcome.payload["host_id"] == delivery.host_id
