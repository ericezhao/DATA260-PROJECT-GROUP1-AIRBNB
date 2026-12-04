"""Dashboard numbers are computed from stored events."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.services import queries
from app.services.documents import document_from_dlq, document_from_envelope
from app.store import MemoryEventStore
from app.workers.handlers import handle_dlq_bytes, handle_domain_event
from shared.auth import CurrentUser
from shared.kafka.envelope import new_event

NOW = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
TRACE = "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47"


def person(role, uid):
    return CurrentUser(user_id=str(uid), role=role, actor_id=f"{role}:{uid}", jti="j", exp=1)


def put(store, event_type, *, actor, entity_type, entity_id, payload, trace_id=TRACE, when=None, key=None):
    event = new_event(
        event_type, source_service="test", actor_id=actor, entity_type=entity_type, entity_id=str(entity_id),
        payload=payload, trace_id=trace_id, idempotency_key=key or f"{event_type}:{entity_id}:{uuid4()}",
    )
    doc = document_from_envelope(event, origin="kafka")
    if when is not None:
        doc["timestamp"] = when
    store.insert_event(doc)
    return doc


def seed_listing(store):
    put(
        store, "property.created", actor="host:5", entity_type="property", entity_id="2001",
        payload={"property_id": 2001, "host_id": 5, "city": "San Jose", "property_type": "apartment", "nightly_price": "180.00", "capacity": 4, "status": "active"},
        when=NOW - timedelta(days=10),
    )


def test_top_bookings_and_revenue_use_real_events():
    store = MemoryEventStore()
    seed_listing(store)
    put(store, "property.viewed", actor="guest:1001", entity_type="property", entity_id="2001",
        payload={"property_id": 2001}, when=NOW - timedelta(days=1), key="view-1")
    put(store, "booking.pending", actor="service:booking-worker", entity_type="reservation", entity_id="res-1",
        payload={"reservation_id": "res-1", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-14", "check_out": "2026-11-18", "nights": 4,
                 "price_breakdown": {"nights": 4, "nightly_price": "90.00", "subtotal": "360.00", "total": "360.00", "currency": "USD"}},
        when=NOW - timedelta(days=1, hours=1))
    put(store, "booking.approved", actor="host:5", entity_type="reservation", entity_id="res-1",
        payload={"reservation_id": "res-1", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-14", "check_out": "2026-11-18"},
        when=NOW - timedelta(days=1))
    admin = person("admin", 1)
    top = queries.top_properties(store, admin, metric="bookings", days=30, city="san jose", limit=10, now=NOW)
    assert top["items"] == [{"property_id": 2001, "title": None, "city": "San Jose", "value": 1}]
    revenue = queries.top_properties(store, admin, metric="revenue", days=30, city=None, limit=10, now=NOW)
    assert revenue["items"][0]["value"] == "360.00"
    try:
        queries.top_properties(store, person("host", 5), metric="revenue", days=30, city=None, limit=10, now=NOW)
    except Exception as exc:
        assert exc.code == "ROLE_FORBIDDEN"
    else:
        raise AssertionError("host should not see revenue")


def test_funnel_scopes_host_and_counts_completed_stays():
    store = MemoryEventStore()
    seed_listing(store)
    put(store, "property.created", actor="host:9", entity_type="property", entity_id="2002",
        payload={"property_id": 2002, "host_id": 9, "city": "Sunnyvale", "property_type": "condo", "nightly_price": "90.00", "capacity": 2, "status": "active"},
        when=NOW - timedelta(days=10))
    put(store, "property.viewed", actor="guest:1001", entity_type="property", entity_id="2001",
        payload={"property_id": 2001}, when=NOW - timedelta(hours=3))
    put(store, "property.viewed", actor="guest:1001", entity_type="property", entity_id="2002",
        payload={"property_id": 2002}, when=NOW - timedelta(hours=3))
    put(store, "booking.requested", actor="guest:1001", entity_type="reservation", entity_id="res-1",
        payload={"property_id": 2001, "guest_id": 1001}, when=NOW - timedelta(hours=2))
    put(store, "booking.approved", actor="host:5", entity_type="reservation", entity_id="res-1",
        payload={"property_id": 2001, "guest_id": 1001, "check_in": "2026-11-14", "check_out": "2026-11-18"},
        when=NOW - timedelta(hours=1))
    body = queries.funnel(store, person("host", 5), days=30, property_id=None, now=NOW)
    counts = {stage["stage"]: stage["count"] for stage in body["stages"]}
    assert counts == {"viewed": 1, "saved": 0, "requested": 1, "approved": 1, "completed": 1}
    assert body["conversion"]["view_to_request"] == "1.000"
    try:
        queries.funnel(store, person("host", 5), days=30, property_id="2002", now=NOW)
    except Exception as exc:
        assert exc.code == "NOT_PROPERTY_HOST"
    else:
        raise AssertionError("expected NOT_PROPERTY_HOST")


def test_cancel_before_check_in_is_not_completed_or_occupied():
    store = MemoryEventStore()
    seed_listing(store)
    put(store, "booking.approved", actor="host:5", entity_type="reservation", entity_id="res-early",
        payload={"reservation_id": "res-early", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-14", "check_out": "2026-11-18"},
        when=NOW - timedelta(days=12))
    put(store, "booking.cancelled", actor="guest:1001", entity_type="reservation", entity_id="res-early",
        payload={"reservation_id": "res-early", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-14", "check_out": "2026-11-18", "cancelled_by": "guest"},
        when=NOW - timedelta(days=11))
    put(store, "booking.approved", actor="host:5", entity_type="reservation", entity_id="res-stay",
        payload={"reservation_id": "res-stay", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-10", "check_out": "2026-11-12"},
        when=NOW - timedelta(days=8))
    funnel = queries.funnel(store, person("host", 5), days=30, property_id=None, now=NOW)
    counts = {stage["stage"]: stage["count"] for stage in funnel["stages"]}
    assert counts["approved"] == 2
    assert counts["completed"] == 1
    dashboard = queries.host_dashboard(store, person("host", 5), days=30, property_id=None, now=NOW)
    assert dashboard["occupancy_rate"] == "0.06"


def test_guest_dashboard_ignores_other_guests_and_reads_ai_outcome():
    store = MemoryEventStore()
    put(store, "booking.requested", actor="guest:1001", entity_type="reservation", entity_id="res-1",
        payload={"property_id": 2001, "guest_id": 1001, "reservation_id": "res-1"}, trace_id=TRACE, when=NOW - timedelta(days=1))
    put(store, "booking.approved", actor="host:5", entity_type="reservation", entity_id="res-1",
        payload={"property_id": 2001, "guest_id": 1001, "reservation_id": "res-1"}, trace_id=TRACE, when=NOW - timedelta(hours=20))
    put(store, "booking.requested", actor="guest:1002", entity_type="reservation", entity_id="res-2",
        payload={"property_id": 2001, "guest_id": 1002, "reservation_id": "res-2"}, trace_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", when=NOW - timedelta(days=1))
    put(store, "ai.requests", actor="guest:1001", entity_type="ai_task", entity_id="task-1",
        payload={"task_id": "task-1"}, trace_id=TRACE, when=NOW - timedelta(days=2))
    put(store, "ai.results", actor="service:ai", entity_type="ai_task", entity_id="task-1",
        payload={"task_id": "task-1", "confidence": "0.80", "consensus": False}, trace_id=TRACE, when=NOW - timedelta(days=2, hours=-1))
    put(store, "ai.decisions", actor="guest:1001", entity_type="ai_task", entity_id="task-1",
        payload={"task_id": "task-1", "decision": "approved"}, trace_id=TRACE, when=NOW - timedelta(days=2, hours=-2))
    body = queries.guest_dashboard(store, person("guest", "1001"), days=30, now=NOW)
    assert body["reservation_status_summary"]["approved"] == 1
    assert body["reservation_status_summary"]["pending_host"] == 0
    assert sum(point["count"] for point in body["bookings_last_30_days"]) == 1
    assert body["average_match_score"] == "0.80"
    assert body["recommendation_approvals"]["approved"] == 1


def test_host_occupancy_revenue_and_reply_time():
    store = MemoryEventStore()
    seed_listing(store)
    put(store, "availability.updated", actor="host:5", entity_type="availability", entity_id="2001",
        payload={"property_id": 2001, "availability_version": 2, "cause": "host_update",
                 "unavailable_ranges": [{"start_date": "2026-11-01", "end_date": "2026-11-06"},
                                        {"start_date": "2026-11-14", "end_date": "2026-11-18"}]},
        when=NOW - timedelta(days=3))
    put(store, "booking.pending", actor="service:booking-worker", entity_type="reservation", entity_id="res-1",
        payload={"reservation_id": "res-1", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-14", "check_out": "2026-11-18", "nights": 4,
                 "price_breakdown": {"total": "200.00", "currency": "USD"}},
        when=NOW - timedelta(days=1, hours=1))
    put(store, "booking.approved", actor="host:5", entity_type="reservation", entity_id="res-1",
        payload={"reservation_id": "res-1", "property_id": 2001, "guest_id": 1001, "host_id": 5,
                 "check_in": "2026-11-14", "check_out": "2026-11-18"},
        when=NOW - timedelta(days=1))
    put(store, "booking.cancelled", actor="guest:1001", entity_type="reservation", entity_id="res-9",
        payload={"property_id": 2001, "guest_id": 1001, "cancelled_by": "guest"}, when=NOW - timedelta(hours=5))
    asked = NOW - timedelta(hours=2)
    put(store, "message.sent", actor="guest:1001", entity_type="message", entity_id="m1",
        payload={"thread_id": "t1", "sender_id": "guest:1001", "receiver_id": "host:5", "is_first_guest_message": True},
        when=asked)
    put(store, "message.sent", actor="host:5", entity_type="message", entity_id="m2",
        payload={"thread_id": "t1", "sender_id": "host:5", "receiver_id": "guest:1001", "is_first_guest_message": False,
                 "reply_to_guest_message_at": asked.strftime("%Y-%m-%dT%H:%M:%SZ")},
        when=asked + timedelta(minutes=30))
    put(store, "review.created", actor="guest:1001", entity_type="review", entity_id="r1",
        payload={"property_id": 2001, "rating": 5}, when=NOW - timedelta(days=1))
    body = queries.host_dashboard(store, person("host", 5), days=30, property_id=None, now=NOW)
    assert body["occupancy_rate"] == "0.15"
    assert body["average_nightly_price"] == "180.00"
    assert body["revenue_trend"][0]["revenue"] == "200.00"
    assert body["funnel"] == {"viewed": 0, "requested": 0, "approved": 1}
    assert body["cancellations"] == {"by_guest": 1, "by_host": 0}
    assert body["response_time_minutes"] == 30
    assert body["response_rate"] == "1.00"
    assert body["rating_trend"] == [{"month": "2026-11", "rating": "5.00"}]


def test_platform_counts_dead_letters_and_workflow_latency():
    store = MemoryEventStore()
    put(store, "booking.requested", actor="guest:1001", entity_type="reservation", entity_id="res-1",
        payload={"property_id": 2001}, when=NOW - timedelta(seconds=2))
    put(store, "booking.pending", actor="service:booking-worker", entity_type="reservation", entity_id="res-1",
        payload={"property_id": 2001, "latency_ms": 90}, when=NOW)
    raw = (
        b'{"original_topic":"booking.requested","partition":1,"offset":4,"trace_id":"7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47",'
        b'"error_code":"ENVELOPE_INVALID","failure_reason":"trace_id is missing","attempts":3,'
        b'"failed_at":"2026-11-20T17:59:00Z","consumer_group":"booking-worker","raw_message":"{}"}'
    )
    handle_dlq_bytes(store, raw, topic="booking.requested.dlq", partition=1, offset=4)
    assert handle_dlq_bytes(store, raw, topic="booking.requested.dlq", partition=1, offset=4) is None
    assert len(store.dlq) == 1
    body = queries.platform_dashboard(store, minutes=60, now=NOW)
    assert body["dead_letter_count"] == 1
    assert body["rejected_envelope_count"] == 1
    assert body["retry_count"] == 2
    assert body["avg_workflow_latency_ms"]["booking"] == 2000
    assert body["events_by_topic"]


def test_trace_orders_steps_and_duplicate_kafka_event_is_ignored():
    store = MemoryEventStore()
    event = new_event(
        "booking.requested", source_service="booking-service", actor_id="guest:1001",
        entity_type="reservation", entity_id="res-1", payload={"property_id": 2001, "latency_ms": 12}, trace_id=TRACE,
    )
    handle_domain_event(store, event, topic="booking.requested", partition=1, offset=4182)
    handle_domain_event(store, event, topic="booking.requested", partition=1, offset=4183)
    assert len(store.events) == 1
    later = new_event(
        "booking.pending", source_service="booking-worker", actor_id="service:booking-worker",
        entity_type="reservation", entity_id="res-1", payload={"property_id": 2001}, trace_id=TRACE,
    )
    doc = document_from_envelope(later, origin="kafka")
    doc["timestamp"] = event.timestamp + timedelta(seconds=1)
    store.insert_event(doc)
    body = queries.trace(store, TRACE)
    assert [step["event_type"] for step in body["steps"]] == ["booking.requested", "booking.pending"]
    assert body["steps"][0]["kafka"] == {"topic": "booking.requested", "partition": 1, "offset": 4182}
    assert body["total_duration_ms"] == 1000
    try:
        queries.trace(store, "missing-trace-id")
    except Exception as exc:
        assert exc.code == "TRACE_NOT_FOUND"


def test_unparseable_dlq_record_is_still_stored():
    store = MemoryEventStore()
    doc = document_from_dlq(b"not-json", topic="booking.requested.dlq", partition=0, offset=1)
    assert doc["error_code"] == "UNPARSEABLE"
    assert store.insert_dlq(doc) is True
