"""HTTP contract: auth, partial ingest, and dashboards served from ingested events."""
import json
from datetime import datetime, timezone
from uuid import uuid4

from shared.kafka.envelope import new_event

TRACE = "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47"


def envelope(event_type, *, actor, entity_type, entity_id, payload, trace_id=TRACE, key=None):
    event = new_event(
        event_type, source_service="test", actor_id=actor, entity_type=entity_type, entity_id=str(entity_id),
        payload=payload, trace_id=trace_id, idempotency_key=key or f"{event_type}:{entity_id}:{uuid4()}",
    )
    return json.loads(event.model_dump_json())


def ingest(client, headers, events):
    return client.post("/api/v1/events/ingest", json={"events": events}, headers=headers)


def test_ingest_requires_auth_and_rejects_oversized_batches(client, guest_headers):
    missing = client.post("/api/v1/events/ingest", json={"events": [{"event_type": "ui.click"}]})
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "UNAUTHORIZED"
    huge = ingest(client, guest_headers, [{}] * 101)
    assert huge.status_code == 413
    assert huge.json()["error"]["code"] == "BATCH_TOO_LARGE"


def test_browser_batch_keeps_valid_ui_events_and_rejects_the_rest(client, guest_headers):
    good = envelope("ui.search_performed", actor="guest:1001", entity_type="property", entity_id="search",
                    payload={"location": "San Jose", "result_count": 12, "latency_ms": 41})
    wrong_actor = envelope("ui.property_viewed", actor="guest:9999", entity_type="property", entity_id="2001", payload={})
    domain = envelope("booking.requested", actor="guest:1001", entity_type="reservation", entity_id="res-1", payload={})
    response = ingest(client, guest_headers, [good, wrong_actor, domain, {"event_type": "nope"}])
    assert response.status_code == 202, response.text
    body = response.json()["data"]
    assert body["accepted"] == 1
    assert body["rejected"] == 3
    assert [item["error_code"] for item in body["rejections"]] == [
        "ENVELOPE_INVALID", "ENVELOPE_INVALID", "ENVELOPE_INVALID",
    ]
    assert [item["field"] for item in body["rejections"]] == ["actor_id", "event_type", "event_id"]
    again = ingest(client, guest_headers, [good])
    assert again.status_code == 202
    assert again.json()["data"] == {"accepted": 1, "rejected": 0, "rejections": []}


def test_dashboards_read_ingested_events(client, service_headers, host_headers, admin_headers, guest_headers):
    events = [
        envelope("property.created", actor="host:5", entity_type="property", entity_id="2001",
                 payload={"property_id": 2001, "host_id": 5, "title": "Sunny 2BR", "city": "San Jose", "nightly_price": "180.00"}),
        envelope("property.viewed", actor="guest:1001", entity_type="property", entity_id="2001", payload={"property_id": 2001}),
        envelope("booking.requested", actor="guest:1001", entity_type="reservation", entity_id="res-1",
                 payload={"property_id": 2001, "guest_id": 1001, "reservation_id": "res-1"}),
        envelope("booking.approved", actor="host:5", entity_type="reservation", entity_id="res-1",
                 payload={"property_id": 2001, "guest_id": 1001, "reservation_id": "res-1", "total_price": "180.00",
                          "check_in": "2026-11-01", "check_out": "2026-11-02"}),
        envelope("ai.requests", actor="guest:1001", entity_type="ai_task", entity_id="task-1",
                 payload={"task_id": "task-1"}, trace_id=TRACE),
        envelope("debate.round.1", actor="service:ai-chair", entity_type="ai_task", entity_id="task-1",
                 payload={"disagreement": {"size": 0.4}, "challenges": [{"to_agent": "matcher"}]}, trace_id=TRACE),
        envelope("ai.results", actor="service:ai-chair", entity_type="ai_task", entity_id="task-1",
                 payload={"task_id": "task-1", "confidence": "0.81", "consensus": False}, trace_id=TRACE),
    ]
    saved = ingest(client, service_headers, events)
    assert saved.status_code == 202, saved.text
    assert saved.json()["data"]["accepted"] == 7

    forbidden = client.get("/api/v1/analytics/host/dashboard", headers=guest_headers)
    assert forbidden.status_code == 403

    host = client.get("/api/v1/analytics/host/dashboard", headers=host_headers)
    assert host.status_code == 200, host.text
    assert host.json()["data"]["funnel"]["approved"] == 1
    assert host.json()["data"]["average_nightly_price"] == "180.00"

    guest = client.get("/api/v1/analytics/guest/dashboard", headers=guest_headers)
    assert guest.status_code == 200, guest.text
    assert guest.json()["data"]["reservation_status_summary"]["approved"] == 1

    revenue = client.get("/api/v1/analytics/properties/top?metric=revenue", headers=host_headers)
    assert revenue.status_code == 403

    top = client.get("/api/v1/analytics/properties/top?metric=bookings&city=San%20Jose", headers=admin_headers)
    assert top.status_code == 200, top.text
    assert top.json()["data"]["items"][0]["property_id"] == 2001

    bad_filter = client.get("/api/v1/analytics/funnel?days=0", headers=admin_headers)
    assert bad_filter.status_code == 422
    assert bad_filter.json()["error"]["code"] == "INVALID_FILTER"

    platform = client.get("/api/v1/analytics/platform/dashboard?minutes=60", headers=admin_headers)
    assert platform.status_code == 200, platform.text
    assert platform.json()["data"]["consumer_lag"] == [{"group": "booking-worker", "topic": "booking.requested", "lag": 0}]

    ai = client.get("/api/v1/analytics/ai/dashboard", headers=admin_headers)
    assert ai.status_code == 200, ai.text
    assert ai.json()["data"]["tasks"] == 1
    assert ai.json()["data"]["challenge_count"] == 1
    assert ai.json()["data"]["dissent_rate"] == "1.00"

    other = client.get("/api/v1/analytics/funnel?property_id=9999", headers=host_headers)
    assert other.status_code == 403
    assert other.json()["error"]["code"] == "NOT_PROPERTY_HOST"

    trace = client.get(f"/api/v1/analytics/traces/{TRACE}", headers=admin_headers)
    assert trace.status_code == 200, trace.text
    kinds = [step["event_type"] for step in trace.json()["data"]["steps"]]
    assert "booking.requested" in kinds and "ai.results" in kinds

    missing = client.get("/api/v1/analytics/traces/does-not-exist", headers=admin_headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TRACE_NOT_FOUND"


def test_openapi_lists_analytics_routes(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/api/v1/events/ingest",
        "/api/v1/analytics/properties/top",
        "/api/v1/analytics/funnel",
        "/api/v1/analytics/geo",
        "/api/v1/analytics/host/dashboard",
        "/api/v1/analytics/guest/dashboard",
        "/api/v1/analytics/platform/dashboard",
        "/api/v1/analytics/ai/dashboard",
        "/api/v1/analytics/traces/{trace_id}",
    ):
        assert path in paths


def test_service_log_counts_as_platform_error(client, service_headers, admin_headers):
    event = envelope(
        "log.worker_failed", actor="service:booking-worker", entity_type="reservation", entity_id="res-9",
        payload={"status": "error", "error": {"code": "DB_TIMEOUT", "message": "timed out"}},
    )
    # Force the timestamp into the platform window even if the clock shifts during the test.
    event["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    saved = ingest(client, service_headers, [event])
    assert saved.status_code == 202, saved.text
    platform = client.get("/api/v1/analytics/platform/dashboard?minutes=60", headers=admin_headers)
    assert platform.json()["data"]["error_count"] == 1
