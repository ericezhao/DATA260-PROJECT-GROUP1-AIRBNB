"""Failure injection and MySQL/Kafka integration for Booking event delivery."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event
from time import monotonic
from uuid import uuid4

import pytest
from kafka import KafkaConsumer
from kafka.errors import KafkaTimeoutError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.database import repository as repo
from app.database.connection import get_session_factory
from app.kafka.outbox import dispatch_one
from app.kafka.worker import BookingWorker, CONSUMER_GROUP, _validate
from app.main import app
from app.models.outbox import BookingOutbox
from app.models.reservations import IdempotencyKey, ProcessedEvent, utc_now
from app.services import booking_events
from app.services.booking_events import BookingKafkaProducer, get_booking_publisher, stage_booking_event
from app.services.property_client import PropertyRecord
from app.services.request_intents import prepare_request
from app.services.status import ReservationStatus as Status
from shared.kafka.consumer import PermanentError, TransientError, process_message, run_consumer
from shared.kafka.envelope import decode_event, encode_event, new_event
from shared.kafka.topics import (
    BOOKING_APPROVED, BOOKING_CANCELLED, BOOKING_DECLINED, BOOKING_PENDING, BOOKING_REJECTED, BOOKING_REQUESTED,
)
from tests.test_booking_api import api, booking_body, response_error, scenario

mysql = pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="requires migrated MySQL")
kafka = pytest.mark.skipif(os.getenv("RUN_BOOKING_KAFKA") != "1", reason="requires isolated Kafka 3.9 and topics")


def requested(property_id=500, guest_id=1001, *, start=2, end=4):
    identifier = str(uuid4())
    return new_event(
        BOOKING_REQUESTED, source_service="booking-service", actor_id=f"guest:{guest_id}",
        entity_type="reservation", entity_id=identifier, trace_id=str(uuid4()),
        payload={
            **booking_body(property_id, start, end), "guest_id": guest_id,
            "reservation_id": identifier, "guest_message": None,
        },
    )


class WorkerProperty:
    def __init__(self, prop, available=True):
        self.prop = prop
        self.available = available

    def get(self, property_id, *, bearer, trace_id):
        assert bearer.startswith("Bearer ") and trace_id
        result = self.prop.get(property_id)
        if result:
            return PropertyRecord.model_validate({
                **self.prop.payload(), "available_for_dates": self.available,
            })
        return None


def insert_property_fixture(session):
    return session.execute(text(
        "INSERT INTO properties (host_id, title, description, property_type, address_line1, city, "
        "state, postal_code, latitude, longitude, capacity, bedrooms, bathrooms, nightly_price) "
        "VALUES (501, 'Booking fixture', 'Booking fixture', 'house', '1 Test Way', 'San Jose', "
        "'CA', '95112', 0, 0, 4, 1, 1, 100.00)"
    )).lastrowid


@pytest.fixture
def delivery(scenario):
    sessions = get_session_factory()
    # The worker locks a real Property row even when its HTTP client is mocked.
    with sessions.begin() as session:
        scenario.property_id = scenario.property.property_id = insert_property_fixture(session)
        scenario.host_id = scenario.property.host_id = 501
    yield scenario
    with sessions.begin() as session:
        session.execute(delete(BookingOutbox).where(BookingOutbox.property_id == scenario.property_id))
        session.execute(text("DELETE FROM properties WHERE property_id=:id"), {"id": scenario.property_id})


@pytest.fixture
def worker_events(delivery):
    events = []

    def event(*, start=2, end=4, guest_count=2):
        result = requested(delivery.property_id, delivery.guest_id, start=start, end=end)
        result.payload["guest_count"] = guest_count
        result = prepare_request(get_session_factory(), result)
        events.append(result)
        return result

    yield event
    with get_session_factory().begin() as session:
        session.execute(delete(ProcessedEvent).where(
            ProcessedEvent.consumer_group == CONSUMER_GROUP,
            ProcessedEvent.idempotency_key.in_([event.idempotency_key for event in events]),
        ))


def outbox_events(property_id):
    with get_session_factory()() as session:
        return list(session.scalars(
            select(BookingOutbox).where(BookingOutbox.property_id == property_id).order_by(BookingOutbox.id),
        ))


def test_worker_validation_and_shared_dlq():
    event = requested()
    event.payload["guest_id"] = 2002
    dead_letters = []

    with pytest.raises(PermanentError):
        _validate(event)
    result, _ = process_message(
        BOOKING_REQUESTED, encode_event(event), _validate,
        lambda topic, value, _headers: dead_letters.append((topic, json.loads(value))),
        partition=2, offset=4, consumer_group=CONSUMER_GROUP,
    )
    assert result == "dlq"
    topic, value = dead_letters[0]
    assert topic == "booking.requested.dlq"
    assert value["error_code"] == "HANDLER_FAILED" and value["attempts"] == 1
    assert value["trace_id"] == event.trace_id


@mysql
def test_outbox_retry_order_and_restart(delivery):
    sessions = get_session_factory()
    lookup = delivery.seed()
    app.dependency_overrides.pop(get_booking_publisher)
    approved = delivery.post("approve", lookup, role="host")
    assert approved.status_code == 200, approved.text
    cancelled = delivery.post("cancel", lookup)
    assert cancelled.status_code == 200, cancelled.text
    rows = outbox_events(delivery.property_id)
    assert [row.envelope["event_type"] for row in rows] == ["booking.approved", "booking.cancelled"]

    class Offline:
        def publish_booking(self, event, property_id):
            assert property_id == delivery.property_id and event.event_type == BOOKING_APPROVED
            raise KafkaTimeoutError("injected timeout")

    assert dispatch_one(sessions, Offline())
    rows = outbox_events(delivery.property_id)
    assert rows[0].attempts == 1 and rows[0].last_error
    assert not dispatch_one(sessions, Offline())
    assert rows[1].attempts == 0
    with sessions.begin() as session:
        session.get(BookingOutbox, rows[0].id).next_attempt_at = utc_now()

    class Online:
        def __init__(self):
            self.sent = []

        def publish_booking(self, event, property_id):
            self.sent.append((event.event_id, property_id))

    restarted = Online()
    assert dispatch_one(sessions, restarted) and dispatch_one(sessions, restarted)
    assert restarted.sent == [(row.envelope["event_id"], delivery.property_id) for row in rows]
    assert all(row.published_at for row in outbox_events(delivery.property_id))


@mysql
def test_request_ack_failure_and_ambiguous_retry(delivery, monkeypatch):
    app.dependency_overrides.pop(get_booking_publisher)

    class Producer:
        def __init__(self):
            self.calls = []

        def publish_booking(self, event, property_id):
            self.calls.append((event, property_id))
            if len(self.calls) == 1:
                raise KafkaTimeoutError("ack unavailable")

    producer = Producer()
    monkeypatch.setattr(booking_events, "get_request_producer", lambda: producer)
    key = str(uuid4())
    body = booking_body(delivery.property_id)
    response_error(delivery.post("request", body, key=key), 503, "BROKER_UNAVAILABLE")
    sessions = get_session_factory()
    with sessions() as session:
        assert session.get(IdempotencyKey, key) is None
    assert outbox_events(delivery.property_id) == []

    accepted = delivery.post("request", body, key=key)
    assert accepted.status_code == 202, accepted.text
    first, second = (entry[0] for entry in producer.calls)
    assert first.entity.entity_id == second.entity.entity_id == accepted.json()["data"]["reservation_id"]
    assert first.idempotency_key == second.idempotency_key
    assert first.trace_id == second.trace_id and first.timestamp == second.timestamp


@mysql
def test_parallel_overlapping_requests_and_duplicate_delivery(delivery, worker_events):
    first, second = worker_events(), worker_events(start=3, end=5)
    sessions = get_session_factory()
    worker = BookingWorker(sessions, WorkerProperty(delivery.property))
    gate = Barrier(2)

    def process(event):
        gate.wait(timeout=10)
        worker(event)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(process, event) for event in (first, second)]
        for result in results:
            result.result(timeout=12)
    for event in (first, second):  # No Property request should be made on this replay.
        worker(event)
    states = [delivery.state({"reservation_id": event.entity.entity_id}) for event in (first, second)]
    assert sorted(states) == [(Status.PENDING_HOST, 2, 2), (Status.REJECTED, 0, 2)]
    outcomes = {row.envelope["event_type"]: row.envelope for row in outbox_events(delivery.property_id)}
    assert outcomes[BOOKING_REJECTED]["payload"]["reason"] == "DATES_UNAVAILABLE"
    assert outcomes[BOOKING_PENDING]["payload"]["price_breakdown"]["total"] == "445.00"
    assert {entry["trace_id"] for entry in outcomes.values()} == {first.trace_id, second.trace_id}


@mysql
@pytest.mark.parametrize(("mode", "reason"), [
    ("missing", "PROPERTY_NOT_FOUND"), ("capacity", "CAPACITY_EXCEEDED"),
])
def test_worker_rejections_and_no_holds(delivery, worker_events, mode, reason):
    event = worker_events(guest_count=5 if mode == "capacity" else 2)
    delivery.property.missing = mode == "missing"
    worker = BookingWorker(get_session_factory(), WorkerProperty(delivery.property))
    worker(event)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.REJECTED, 0, 2)
    entry, = outbox_events(delivery.property_id)
    assert entry.envelope["payload"]["reason"] == reason


@mysql
def test_property_failure_retries_without_sql_side_effects(delivery, worker_events):
    event = worker_events()
    delivery.property.unavailable = True
    worker = BookingWorker(get_session_factory(), WorkerProperty(delivery.property))
    with pytest.raises(TransientError):
        worker(event)
    dlq, pauses = [], []
    status, _ = process_message(
        BOOKING_REQUESTED, encode_event(event), worker,
        lambda topic, value, _headers: dlq.append((topic, json.loads(value))),
        sleep=pauses.append,
    )
    assert status == "dlq" and pauses == [1, 2]
    assert dlq[0][1]["error_code"] == "RETRIES_EXHAUSTED"
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (None, 0, 0)
    assert outbox_events(delivery.property_id) == []


@mysql
@kafka
def test_real_kafka_request_worker_dispatch_and_dlq(delivery):
    """Uses the real producer, shared manual-commit consumer, and MySQL dispatcher."""
    app.dependency_overrides.pop(get_booking_publisher)
    sessions = get_session_factory()
    worker = BookingWorker(sessions, WorkerProperty(delivery.property))
    stop = Event()
    bootstrap = settings.kafka_bootstrap_servers
    dlq_topic = "booking.requested.dlq"
    topics = [BOOKING_PENDING, BOOKING_REJECTED, BOOKING_APPROVED, BOOKING_DECLINED, BOOKING_CANCELLED, dlq_topic]
    outcomes = KafkaConsumer(
        *topics, bootstrap_servers=bootstrap, auto_offset_reset="earliest", enable_auto_commit=False,
    )
    accepted_ids = []

    def request(*, start=2, end=4):
        response = delivery.post("request", booking_body(delivery.property_id, start, end))
        assert response.status_code == 202, response.text
        data = response.json()["data"]
        accepted_ids.append(data["reservation_id"])
        return data

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            process = pool.submit(
                run_consumer, [BOOKING_REQUESTED], CONSUMER_GROUP, worker,
                bootstrap_servers=bootstrap, client_id="booking-test-worker", stop_event=stop,
            )
            try:
                data = request()
                conflict = request(start=3, end=5)
                adjacent = request(start=4, end=6)
                producer = BookingKafkaProducer("booking-test-outbox")
                try:
                    duplicate = new_event(
                        BOOKING_REQUESTED, source_service="booking-service", actor_id=f"guest:{delivery.guest_id}",
                        entity_type="reservation", entity_id=data["reservation_id"], trace_id=data["trace_id"],
                        payload={
                            **booking_body(delivery.property_id), "reservation_id": data["reservation_id"],
                            "guest_id": delivery.guest_id, "guest_message": None,
                        },
                    )
                    producer.publish_booking(duplicate, delivery.property_id)
                    invalid = new_event(
                        BOOKING_REQUESTED, source_service="booking-test", actor_id=f"guest:{delivery.guest_id}",
                        entity_type="reservation", entity_id=str(uuid4()), trace_id=data["trace_id"],
                        payload={"property_id": delivery.property_id, "bad": True},
                    )
                    producer.publish_booking(invalid, delivery.property_id)
                    received = {}
                    dead_letters = []

                    def drain_until(expected, *, include_dlq=False):
                        deadline = monotonic() + 20
                        while monotonic() < deadline and (
                            not expected <= received.keys() or (include_dlq and not dead_letters)
                        ):
                            if process.done():
                                process.result()
                            dispatch_one(sessions, producer)
                            for messages in outcomes.poll(timeout_ms=250).values():
                                for message in messages:
                                    if message.topic == dlq_topic:
                                        value = json.loads(message.value)
                                        if invalid.entity.entity_id in value["raw_message"]:
                                            dead_letters.append(value)
                                        continue
                                    event = decode_event(message.value)
                                    if event.entity.entity_id in accepted_ids:
                                        assert message.key == str(delivery.property_id).encode()
                                        received[(message.topic, event.entity.entity_id)] = event
                        assert expected <= received.keys(), received.keys()
                        if include_dlq:
                            assert dead_letters and dead_letters[0]["error_code"] == "HANDLER_FAILED"

                    drain_until({
                        (BOOKING_PENDING, data["reservation_id"]), (BOOKING_PENDING, adjacent["reservation_id"]),
                        (BOOKING_REJECTED, conflict["reservation_id"]),
                    }, include_dlq=True)
                    assert received[(BOOKING_PENDING, data["reservation_id"])].trace_id == data["trace_id"]
                    rejected = received[(BOOKING_REJECTED, conflict["reservation_id"])]
                    assert rejected.payload["reason"] == "DATES_UNAVAILABLE"
                    assert delivery.state(data) == (Status.PENDING_HOST, 2, 2)
                    assert delivery.state(adjacent) == (Status.PENDING_HOST, 2, 2)
                    assert delivery.state(conflict) == (Status.REJECTED, 0, 2)
                    assert len(outbox_events(delivery.property_id)) == 3

                    for action, reservation, role in (
                        ("approve", data, "host"), ("decline", adjacent, "host"), ("cancel", data, "guest"),
                    ):
                        response = delivery.post(action, {"reservation_id": reservation["reservation_id"]}, role=role)
                        assert response.status_code == 200, response.text
                    drain_until({
                        (BOOKING_APPROVED, data["reservation_id"]), (BOOKING_DECLINED, adjacent["reservation_id"]),
                        (BOOKING_CANCELLED, data["reservation_id"]),
                    })
                    approved = received[(BOOKING_APPROVED, data["reservation_id"])]
                    assert approved.source_service == "booking-service"
                    assert approved.actor_id == f"host:{delivery.host_id}"
                    assert approved.entity.entity_type == "reservation"
                    assert approved.trace_id == data["trace_id"]
                    assert approved.idempotency_key == f"booking.approved:{data['reservation_id']}"
                    stay = booking_body(delivery.property_id)
                    assert approved.payload == {
                        "reservation_id": data["reservation_id"], "property_id": delivery.property_id,
                        "guest_id": delivery.guest_id, "host_id": delivery.host_id,
                        "check_in": stay["check_in"], "check_out": stay["check_out"],
                    }
                    assert received[(BOOKING_CANCELLED, data["reservation_id"])].trace_id == data["trace_id"]
                    assert delivery.state(data) == (Status.CANCELLED, 0, 4)
                    assert delivery.state(adjacent) == (Status.DECLINED, 0, 3)
                finally:
                    producer.close()
            finally:
                stop.set()
                process.result(timeout=15)
    finally:
        outcomes.close()
        with sessions.begin() as session:
            session.execute(delete(ProcessedEvent).where(
                ProcessedEvent.consumer_group == CONSUMER_GROUP,
                ProcessedEvent.idempotency_key.in_([f"booking.requested:{identifier}" for identifier in accepted_ids]),
            ))


@mysql
def test_dispatcher_skip_locked_does_not_send_row_twice(delivery):
    sessions = get_session_factory()
    lookup = delivery.seed()
    app.dependency_overrides.pop(get_booking_publisher)
    response = delivery.post("approve", lookup, role="host")
    assert response.status_code == 200, response.text
    locked, release = Event(), Event()
    sent = []

    class Producer:
        def publish_booking(self, event, property_id):
            sent.append(event.event_id)
            locked.set()
            assert release.wait(8)

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(dispatch_one, sessions, Producer())
        try:
            assert locked.wait(5)
            assert not dispatch_one(sessions, Producer())
        finally:
            release.set()
        assert first.result(timeout=10)
    assert len(sent) == 1 and outbox_events(delivery.property_id)[0].published_at is not None


@mysql
def test_worker_outcome_staging_failure_rolls_back_holds_and_processed_key(delivery, worker_events, monkeypatch):
    from app.kafka import worker as worker_module

    event = worker_events()
    worker = BookingWorker(get_session_factory(), WorkerProperty(delivery.property))

    def fail(*_args):
        raise TransientError("injected outcome staging failure")

    with monkeypatch.context() as patch:
        patch.setattr(worker_module, "stage_booking_event", fail)
        with pytest.raises(TransientError):
            worker(event)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (None, 0, 0)
    assert outbox_events(delivery.property_id) == []
    worker(event)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.PENDING_HOST, 2, 2)


@mysql
def test_broker_ack_then_http_commit_failure_can_still_be_processed(delivery, monkeypatch):
    """A broker ack survives a failed MySQL transaction on the HTTP side."""
    from sqlalchemy.exc import OperationalError

    sessions = get_session_factory()
    app.dependency_overrides.pop(get_booking_publisher)
    sent = []

    class AcknowledgingProducer:
        def publish_booking(self, event, property_id):
            sent.append(event)

    def fail(*_args):
        raise OperationalError(None, None, RuntimeError("injected MySQL failure after broker ack"))

    monkeypatch.setattr(booking_events, "get_request_producer", AcknowledgingProducer)
    key = str(uuid4())
    with monkeypatch.context() as patch:
        patch.setattr(repo, "complete_http_key", fail)
        response_error(delivery.post("request", booking_body(delivery.property_id), key=key),
                       503, "SERVICE_UNAVAILABLE")

    event, = sent
    with sessions() as session:
        assert session.get(IdempotencyKey, key) is None
    worker = BookingWorker(sessions, WorkerProperty(delivery.property))
    try:
        worker(event)
        assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.PENDING_HOST, 2, 2)
        delivery.property.unavailable = True
        retry = delivery.post("request", booking_body(delivery.property_id), key=key)
        assert retry.status_code == 202
        assert retry.json()["data"]["trace_id"] == event.trace_id
        assert len(sent) == 1
    finally:
        with sessions.begin() as session:
            session.execute(delete(ProcessedEvent).where(
                ProcessedEvent.consumer_group == CONSUMER_GROUP,
                ProcessedEvent.idempotency_key == event.idempotency_key,
            ))


@mysql
def test_worker_rejects_unreceipted_or_modified_message(delivery, worker_events):
    worker = BookingWorker(get_session_factory(), WorkerProperty(delivery.property))
    unknown = requested(delivery.property_id, delivery.guest_id)
    changed = worker_events()
    changed.payload["guest_count"] -= 1
    for event in (unknown, changed):
        with pytest.raises(PermanentError, match="authorization receipt"):
            worker(event)
        assert delivery.state({"reservation_id": event.entity.entity_id}) == (None, 0, 0)
    assert outbox_events(delivery.property_id) == []


@mysql
@kafka
def test_real_broker_ack_recovered_after_http_storage_failure(delivery, monkeypatch):
    """Read an acknowledged request back from the real broker after SQL rollback."""
    from kafka import TopicPartition
    from sqlalchemy.exc import OperationalError

    sessions = get_session_factory()
    app.dependency_overrides.pop(get_booking_publisher)
    producer = BookingKafkaProducer("booking-acceptance-failure-test")
    acknowledgments = []

    class Confirmed:
        def publish_booking(self, event, property_id):
            metadata = producer.publish(event.event_type, event, key=str(property_id))
            acknowledgments.append((metadata, event))

    monkeypatch.setattr(booking_events, "get_request_producer", Confirmed)
    key = str(uuid4())

    def fail(*_args):
        raise OperationalError(None, None, RuntimeError("injected post-ack SQL failure"))

    try:
        with monkeypatch.context() as patch:
            patch.setattr(repo, "complete_http_key", fail)
            response_error(delivery.post("request", booking_body(delivery.property_id), key=key),
                           503, "SERVICE_UNAVAILABLE")
        metadata, expected = acknowledgments[0]
        with sessions() as session:
            assert session.get(IdempotencyKey, key) is None
        from kafka import OffsetAndMetadata

        test_group = f"booking-recovery-test-{uuid4()}"
        partition = TopicPartition(metadata.topic, metadata.partition)

        def connect():
            consumer = KafkaConsumer(
                bootstrap_servers=settings.kafka_bootstrap_servers, enable_auto_commit=False, group_id=test_group,
            )
            consumer.assign([partition])
            return consumer

        def consume_once(consumer):
            records = consumer.poll(timeout_ms=5000, max_records=1)
            return decode_event(records[partition][0].value)

        consumer = connect()
        try:
            consumer.seek(partition, metadata.offset)
            consumer.commit({partition: OffsetAndMetadata(metadata.offset, "", -1)})
            event = consume_once(consumer)
            assert event == expected
            BookingWorker(sessions, WorkerProperty(delivery.property))(event)
            # Crash boundary: MySQL committed; the next Kafka offset did not.
            assert consumer.committed(partition) == metadata.offset
        finally:
            consumer.close()

        restarted = connect()
        try:
            offset = restarted.committed(partition)
            assert offset == metadata.offset
            restarted.seek(partition, offset)
            replay = consume_once(restarted)
            assert replay == expected
            BookingWorker(sessions, WorkerProperty(delivery.property))(replay)
            restarted.commit({partition: OffsetAndMetadata(offset + 1, "", -1)})
        finally:
            restarted.close()

        assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.PENDING_HOST, 2, 2)
        assert len(outbox_events(delivery.property_id)) == 1
    finally:
        producer.close()
        if acknowledgments:
            with sessions.begin() as session:
                session.execute(delete(ProcessedEvent).where(
                    ProcessedEvent.consumer_group == CONSUMER_GROUP,
                    ProcessedEvent.idempotency_key == acknowledgments[0][1].idempotency_key,
                ))


@mysql
def test_real_connection_refusal_leaves_no_http_processing_record(delivery, monkeypatch):
    import socket

    app.dependency_overrides.pop(get_booking_publisher)
    key = str(uuid4())
    with socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        monkeypatch.setattr(settings, "kafka_bootstrap_servers", f"127.0.0.1:{unavailable.getsockname()[1]}")
        monkeypatch.setattr(booking_events, "get_request_producer", lambda: BookingKafkaProducer("booking-offline-test"))
        response_error(delivery.post("request", booking_body(delivery.property_id), key=key),
                       503, "BROKER_UNAVAILABLE")
    with get_session_factory()() as session:
        assert session.get(IdempotencyKey, key) is None


@mysql
@kafka
def test_dispatcher_restart_after_real_ack_reuses_exact_envelope(delivery):
    from kafka import TopicPartition

    sessions = get_session_factory()
    lookup = delivery.seed()
    app.dependency_overrides.pop(get_booking_publisher)
    assert delivery.post("approve", lookup, role="host").status_code == 200
    producer = BookingKafkaProducer("booking-dispatcher-crash-test")
    acknowledgments = []

    class Sender:
        def __init__(self, crash):
            self.crash = crash

        def publish_booking(self, event, property_id):
            acknowledgments.append(producer.publish(event.event_type, event, key=str(property_id)))
            if self.crash:
                raise RuntimeError("Injected crash after Kafka acknowledgment")

    try:
        with pytest.raises(RuntimeError, match="Injected crash"):
            dispatch_one(sessions, Sender(crash=True))
        row, = outbox_events(delivery.property_id)
        assert row.published_at is None and row.attempts == 0
        assert dispatch_one(sessions, Sender(crash=False))
        row, = outbox_events(delivery.property_id)
        assert row.published_at is not None and row.attempts == 1
        consumer = KafkaConsumer(
            bootstrap_servers=settings.kafka_bootstrap_servers, enable_auto_commit=False, group_id=None,
        )
        try:
            expected = [meta.offset for meta in acknowledgments]
            partition = TopicPartition(acknowledgments[0].topic, acknowledgments[0].partition)
            consumer.assign([partition])
            consumer.seek(partition, expected[0])
            received = {}
            deadline = monotonic() + 6
            while monotonic() < deadline and len(received) < 2:
                for record in consumer.poll(timeout_ms=500).get(partition, []):
                    if record.offset in expected:
                        received[record.offset] = decode_event(record.value)
            assert expected[0] < expected[1]
            assert received[expected[0]] == received[expected[1]]
            assert received[expected[0]].idempotency_key == row.event_key
        finally:
            consumer.close()
    finally:
        producer.close()


@mysql
def test_delayed_request_rejects_past_stay_before_calling_property(delivery, worker_events):
    event = worker_events(start=-3, end=-1)

    class Unreachable:
        def get(self, *_args, **_kwargs):
            pytest.fail("Property detail rejects past dated lookups")

    BookingWorker(get_session_factory(), Unreachable())(event)
    lookup = {"reservation_id": event.entity.entity_id}
    assert delivery.state(lookup) == (Status.REJECTED, 0, 2)
    row, = outbox_events(delivery.property_id)
    assert row.envelope["payload"]["reason"] == "DATES_UNAVAILABLE"


def insert_availability_block(session, event, *, source="host"):
    session.execute(text(
        "INSERT INTO availability_blocks (property_id, start_date, end_date, status, source) "
        "VALUES (:property_id, :check_in, :check_out, :status, :source)"
    ), {
        **{field: event.payload[field] for field in ("property_id", "check_in", "check_out")},
        "status": "blocked" if source == "host" else "held", "source": source,
    })


@mysql
def test_locked_host_block_overrides_available_property_response(delivery, worker_events):
    event = worker_events()
    sessions = get_session_factory()
    with sessions.begin() as session:
        insert_availability_block(session, event)
    BookingWorker(sessions, WorkerProperty(delivery.property, available=True))(event)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.REJECTED, 0, 2)
    row, = outbox_events(delivery.property_id)
    assert row.envelope["payload"]["reason"] == "DATES_UNAVAILABLE"


@mysql
@pytest.mark.parametrize("available", [False, None])
def test_locked_sql_allows_stay_with_stale_http_availability(delivery, worker_events, available):
    event = worker_events()
    sessions = get_session_factory()
    with sessions.begin() as session:
        # A lagging projection may still show a Booking hold already released in Booking.
        insert_availability_block(session, event, source="booking")
        insert_availability_block(session, requested(delivery.property_id, start=1, end=2))
        insert_availability_block(session, requested(delivery.property_id, start=4, end=5))
    worker = BookingWorker(sessions, WorkerProperty(delivery.property, available=available))
    worker(event)
    worker(event)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.PENDING_HOST, 2, 2)
    row, = outbox_events(delivery.property_id)
    assert row.envelope["payload"]["reservation_id"] == event.entity.entity_id


@contextmanager
def property_writer(sessions):
    """Stand-in for Sanjana's proposed Property write transaction."""
    with sessions.begin() as session:
        session.connection(execution_options={"isolation_level": "READ COMMITTED"})
        yield session


def take_host_write_lock(session, property_id):
    result = session.execute(text(
        "UPDATE properties SET availability_version = availability_version + 1 "
        "WHERE property_id = :property_id AND availability_version = 1"
    ), {"property_id": property_id})
    assert result.rowcount == 1


def host_nights_conflict(session, event):
    # Exercise the agreed Property protocol pending integration with its endpoint.
    return session.scalar(text(
        "SELECT 1 FROM reservation_nights WHERE property_id = :property_id "
        "AND night_date >= :check_in AND night_date < :check_out LIMIT 1"
    ), {field: event.payload[field] for field in ("property_id", "check_in", "check_out")}) is not None


@mysql
@pytest.mark.parametrize("attempt", range(10))
def test_host_wins_and_booking_uses_current_read_after_waiting(delivery, worker_events, monkeypatch, attempt):
    event = worker_events()
    sessions = get_session_factory()
    booking_at_lock = Event()
    original = repo.lock_property_availability

    def notify_before_lock(session, property_id):
        assert not session.scalar(text(
            "SELECT 1 FROM availability_blocks WHERE property_id=:id"
        ), {"id": property_id})
        booking_at_lock.set()
        return original(session, property_id)

    monkeypatch.setattr(repo, "lock_property_availability", notify_before_lock)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with property_writer(sessions) as host:
            take_host_write_lock(host, delivery.property_id)
            assert not host_nights_conflict(host, event)
            future = executor.submit(BookingWorker(sessions, WorkerProperty(delivery.property)), event)
            assert booking_at_lock.wait(5)
            insert_availability_block(host, event)
        future.result(timeout=10)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.REJECTED, 0, 2)
    row, = outbox_events(delivery.property_id)
    assert row.envelope["payload"]["reason"] == "DATES_UNAVAILABLE"


@mysql
@pytest.mark.parametrize("rollback", [False] * 10 + [True])
def test_booking_lock_held_until_commit_or_rollback(delivery, worker_events, monkeypatch, rollback):
    event = worker_events()
    sessions = get_session_factory()
    booking_staged = Event()
    host_at_lock = Event()
    finish_booking = Event()
    original = BookingWorker._stage_outcome

    def pause_before_commit(*args):
        original(*args)
        booking_staged.set()
        assert finish_booking.wait(5)
        if rollback:
            raise RuntimeError("Abort Booking transaction")

    def try_host_block():
        with property_writer(sessions) as host:
            host_at_lock.set()
            take_host_write_lock(host, delivery.property_id)
            if host_nights_conflict(host, event):
                host.rollback()
                return False
            insert_availability_block(host, event)
            return True

    monkeypatch.setattr(BookingWorker, "_stage_outcome", staticmethod(pause_before_commit))
    with ThreadPoolExecutor(max_workers=2) as executor:
        booking = executor.submit(BookingWorker(sessions, WorkerProperty(delivery.property)), event)
        try:
            assert booking_staged.wait(5)
            with property_writer(sessions) as host:
                with pytest.raises(OperationalError) as locked:
                    host.execute(text(
                        "SELECT property_id FROM properties WHERE property_id=:id FOR UPDATE NOWAIT"
                    ), {"id": delivery.property_id})
                assert locked.value.orig.args[0] == 3572
            competing_host = executor.submit(try_host_block)
            assert host_at_lock.wait(5)
        finally:
            finish_booking.set()
        if rollback:
            with pytest.raises(RuntimeError, match="Abort Booking transaction"):
                booking.result(timeout=10)
        else:
            booking.result(timeout=10)
        assert competing_host.result(timeout=10) is rollback

    expected = (None, 0, 0) if rollback else (Status.PENDING_HOST, 2, 2)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == expected


@mysql
@pytest.mark.parametrize("attempt", range(10))
def test_different_listings_progress_after_both_conflict_reads(delivery, worker_events, monkeypatch, attempt):
    event = worker_events()
    sessions = get_session_factory()
    with sessions.begin() as session:
        other_property = insert_property_fixture(session)
    host_event = requested(other_property)
    reads_complete = Barrier(2)
    original = repo.has_date_conflict

    def wait_after_night_check(*args, **kwargs):
        result = original(*args, **kwargs)
        assert kwargs["for_update"] is False
        reads_complete.wait(timeout=5)
        return result

    def write_host_block():
        with property_writer(sessions) as host:
            take_host_write_lock(host, other_property)
            assert not host_nights_conflict(host, host_event)
            reads_complete.wait(timeout=5)
            insert_availability_block(host, host_event)

    monkeypatch.setattr(repo, "has_date_conflict", wait_after_night_check)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            booking = executor.submit(BookingWorker(sessions, WorkerProperty(delivery.property)), event)
            host = executor.submit(write_host_block)
            booking.result(timeout=10)
            host.result(timeout=10)
        assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.PENDING_HOST, 2, 2)
        with sessions() as session:
            assert repo.has_host_block(
                session, other_property,
                datetime.fromisoformat(host_event.payload["check_in"]).date(),
                datetime.fromisoformat(host_event.payload["check_out"]).date(),
            )
    finally:
        with sessions.begin() as session:
            session.execute(text("DELETE FROM properties WHERE property_id=:id"), {"id": other_property})


@mysql
def test_worker_sets_connection_isolation_before_receipt_and_processing(delivery, worker_events, monkeypatch):
    event = worker_events()
    sessions = get_session_factory()
    with sessions() as session:
        baseline = session.scalar(text("SELECT @@transaction_isolation"))

    seen = {}
    for name in ("already_processed", "mark_processed", "lock_property_availability",
                 "has_host_block", "has_date_conflict", "create_nightly_holds"):
        original = getattr(repo, name)

        def observe(session, *args, name=name, original=original, **kwargs):
            assert session.scalar(text("SELECT @@transaction_isolation")) == "READ-COMMITTED"
            connection = session.connection()
            seen[name] = (connection, connection.get_transaction())
            return original(session, *args, **kwargs)

        monkeypatch.setattr(repo, name, observe)

    BookingWorker(sessions, WorkerProperty(delivery.property))(event)
    assert set(seen) == {"already_processed", "mark_processed", "lock_property_availability",
                         "has_host_block", "has_date_conflict", "create_nightly_holds"}
    assert len({value for key, value in seen.items() if key != "already_processed"}) == 1
    with sessions() as session:
        assert session.scalar(text("SELECT @@transaction_isolation")) == baseline


@mysql
def test_missing_property_row_cannot_create_hold(delivery, worker_events):
    event = worker_events()
    sessions = get_session_factory()
    with sessions.begin() as session:
        session.execute(text("DELETE FROM properties WHERE property_id=:id"), {"id": delivery.property_id})
    BookingWorker(sessions, WorkerProperty(delivery.property))(event)
    assert delivery.state({"reservation_id": event.entity.entity_id}) == (Status.REJECTED, 0, 2)
    row, = outbox_events(delivery.property_id)
    assert row.envelope["payload"]["reason"] == "PROPERTY_NOT_FOUND"
