"""property-availability-sync and property-rating-sync consumers (API doc 7.5, 3.2, 3.3)."""
import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.cache.redis_cache import PropertyCache
from app.database.session import session_factory
from app.workers.handlers import AVAILABILITY_GROUP, RATING_GROUP, make_handler
from shared.kafka import new_event
from shared.kafka.consumer import process_message

from .conftest import TEST_GUEST, TEST_HOST, token

T = date.today()
_KEYS: list[str] = []          # idempotency keys created by these tests (cleaned up afterwards)
_RIDS: list[str] = []          # reservation ids used by these tests (state rows cleaned up afterwards)
D = lambda n: (T + timedelta(days=n)).isoformat()  # noqa: E731


def booking(topic, pid, rid, ci=D(30), co=D(33), guest=TEST_GUEST, **extra):
    payload = {"reservation_id": rid, "property_id": pid, "guest_id": guest, "host_id": TEST_HOST,
               "check_in": ci, "check_out": co, **extra}
    ev = new_event(topic, source_service="booking-worker", actor_id=f"guest:{guest}", entity_type="reservation",
                   entity_id=rid, payload=payload, trace_id=str(uuid.uuid4()))
    _KEYS.append(ev.idempotency_key)
    _RIDS.append(rid)
    return ev


def review(pid, rating, rid=None):
    rid = rid or str(uuid.uuid4())
    ev = new_event("review.created", source_service="review-service", actor_id=f"guest:{TEST_GUEST}",
                   entity_type="review", entity_id=uuid.uuid4().hex[:24], trace_id=str(uuid.uuid4()),
                   payload={"review_id": uuid.uuid4().hex[:24], "reservation_id": rid, "property_id": pid,
                            "guest_id": TEST_GUEST, "host_id": TEST_HOST, "rating": rating})
    _KEYS.append(ev.idempotency_key)
    return ev


@pytest.fixture
def avail(engine, redis_fake, publisher):
    return make_handler(session_factory(), AVAILABILITY_GROUP, PropertyCache(redis_fake), publisher)


@pytest.fixture
def rating(engine, redis_fake):
    return make_handler(session_factory(), RATING_GROUP, PropertyCache(redis_fake))


@pytest.fixture(autouse=True)
def _clean_processed(engine):
    yield
    with engine.begin() as c:
        for key in _KEYS:
            c.execute(text("DELETE FROM property_processed_events WHERE idempotency_key = :k"), {"k": key})
        for rid in _RIDS:
            c.execute(text("DELETE FROM property_reservation_states WHERE reservation_id = :r"), {"r": rid})
    _KEYS.clear()
    _RIDS.clear()


def blocks(engine, pid):
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text(
            "SELECT status, source, reservation_id, guest_id, start_date, end_date FROM availability_blocks "
            "WHERE property_id=:p ORDER BY start_date"), {"p": pid})]


def version(engine, pid):
    with engine.connect() as c:
        return c.execute(text("SELECT availability_version FROM properties WHERE property_id=:p"), {"p": pid}).scalar()


# ---------- availability sync ----------

def test_pending_inserts_held_block_bumps_version_publishes(avail, make_property, engine, publisher, redis_fake):
    pid, rid = make_property(), str(uuid.uuid4())
    redis_fake.store[f"property:{pid}"] = "{}"
    redis_fake.store[f"availability:{pid}:{D(0)}_{D(60)}"] = "{}"
    ev = booking("booking.pending", pid, rid, nights=3, price_breakdown={})
    avail(ev)
    assert blocks(engine, pid) == [("held", "booking", rid, TEST_GUEST, T + timedelta(30), T + timedelta(33))]
    assert version(engine, pid) == 2
    [out] = publisher.of("availability.updated")
    assert out["key"] == str(pid) and out["env"].trace_id == ev.trace_id
    assert out["env"].payload == {"property_id": pid, "availability_version": 2, "cause": "booking_pending",
                                  "reservation_id": rid,
                                  "unavailable_ranges": [{"start_date": D(30), "end_date": D(33)}]}
    assert f"property:{pid}" not in redis_fake.store
    assert not any(k.startswith(f"availability:{pid}:") for k in redis_fake.store)
    assert redis_fake.store["search_epoch"] == "1"


def test_approved_held_to_booked_then_cancel_deletes(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    avail(booking("booking.pending", pid, rid))
    avail(booking("booking.approved", pid, rid))
    assert blocks(engine, pid)[0][0] == "booked" and version(engine, pid) == 3
    avail(booking("booking.cancelled", pid, rid, cancelled_by="guest:1", cancellation_reason="x",
                  previous_status="approved"))
    assert blocks(engine, pid) == [] and version(engine, pid) == 4
    causes = [e["env"].payload["cause"] for e in publisher.of("availability.updated")]
    assert causes == ["booking_pending", "booking_approved", "booking_released"]
    assert publisher.of("availability.updated")[-1]["env"].payload["unavailable_ranges"] == []


def test_declined_releases(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    avail(booking("booking.pending", pid, rid))
    avail(booking("booking.declined", pid, rid, reason="no"))
    assert blocks(engine, pid) == []
    assert publisher.of("availability.updated")[-1]["env"].payload["cause"] == "booking_released"


def test_approved_without_pending_creates_booked(avail, make_property, engine):
    pid, rid = make_property(), str(uuid.uuid4())
    avail(booking("booking.approved", pid, rid))
    assert blocks(engine, pid)[0][:3] == ("booked", "booking", rid)


def test_duplicate_event_skipped(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    ev = booking("booking.pending", pid, rid)
    avail(ev)
    avail(ev)                                                   # redelivery: same idempotency_key
    assert len(blocks(engine, pid)) == 1 and version(engine, pid) == 2
    assert len(publisher.of("availability.updated")) == 1
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM property_processed_events WHERE consumer_group=:g AND "
                              "idempotency_key=:k"), {"g": AVAILABILITY_GROUP, "k": ev.idempotency_key}).scalar() == 1


def test_release_without_block_and_unknown_property_are_noops(avail, make_property, engine, publisher):
    pid = make_property()
    avail(booking("booking.cancelled", pid, str(uuid.uuid4())))
    avail(booking("booking.pending", 999999999, str(uuid.uuid4())))
    assert version(engine, pid) == 1 and publisher.events == []


def test_booked_guest_sees_full_address(avail, make_property, client):
    pid, rid = make_property(), str(uuid.uuid4())
    url, who = "/api/v1/properties/get", token("guest", TEST_GUEST)
    assert "line1" not in client.post(url, json={"property_id": pid}, headers=who).json()["data"]["address"]
    avail(booking("booking.pending", pid, rid))
    assert "line1" not in client.post(url, json={"property_id": pid}, headers=who).json()["data"]["address"]
    avail(booking("booking.approved", pid, rid))
    assert client.post(url, json={"property_id": pid}, headers=who).json()["data"]["address"]["line1"] == "1 Test St"


def test_host_update_with_stale_version_after_booking_event_409(avail, make_property, client):
    pid = make_property()
    avail(booking("booking.pending", pid, str(uuid.uuid4()), ci=D(40), co=D(42)))
    r = client.post("/api/v1/properties/availability/update", headers=token("host", TEST_HOST),
                    json={"property_id": pid, "expected_version": 1,
                          "changes": [{"action": "block", "start_date": D(50), "end_date": D(51)}]})
    assert r.status_code == 409 and r.json()["error"]["fields"] == {"current_version": 2}


def _dlq(avail_or_rating, topic, raw):
    sent = []
    status, _ = process_message(topic, raw, avail_or_rating, lambda t, v, h: sent.append((t, json.loads(v))),
                                consumer_group=AVAILABILITY_GROUP, sleep=lambda s: None)
    return status, sent


def test_malformed_envelope_goes_to_dlq(avail):
    raw = json.dumps({"event_type": "booking.pending", "payload": {}}).encode()
    status, sent = _dlq(avail, "booking.pending", raw)
    assert status == "dlq" and sent[0][0] == "booking.pending.dlq"
    assert sent[0][1]["error_code"] == "ENVELOPE_INVALID" and sent[0][1]["attempts"] == 1


def test_payload_missing_fields_goes_to_dlq(avail, make_property):
    ev = booking("booking.pending", make_property(), str(uuid.uuid4()))
    data = json.loads(ev.model_dump_json())
    del data["payload"]["check_in"]
    status, sent = _dlq(avail, "booking.pending", json.dumps(data).encode())
    assert status == "dlq" and sent[0][1]["error_code"] == "HANDLER_FAILED"
    assert "check_in" in sent[0][1]["failure_reason"] and sent[0][1]["trace_id"] == ev.trace_id


def test_bad_dates_go_to_dlq(avail, make_property):
    ev = booking("booking.pending", make_property(), str(uuid.uuid4()), ci=D(5), co=D(5))
    status, sent = _dlq(avail, "booking.pending", ev.model_dump_json().encode())
    assert status == "dlq" and "check_out" in sent[0][1]["failure_reason"]


def test_publish_failure_rolls_back_retries_then_dlq(avail, make_property, engine, publisher):
    pid = make_property()
    publisher.fail = True
    ev = booking("booking.pending", pid, str(uuid.uuid4()))
    status, sent = _dlq(avail, "booking.pending", ev.model_dump_json().encode())
    assert status == "dlq" and sent[0][1]["error_code"] == "RETRIES_EXHAUSTED" and sent[0][1]["attempts"] == 3
    assert blocks(engine, pid) == [] and version(engine, pid) == 1      # every attempt rolled back
    publisher.fail = False
    assert _dlq(avail, "booking.pending", ev.model_dump_json().encode())[0] == "ok"   # replay applies once
    assert len(blocks(engine, pid)) == 1


# ---------- rating sync ----------

def rating_of(engine, pid):
    with engine.connect() as c:
        return tuple(c.execute(text("SELECT rating, review_count, version FROM properties WHERE property_id=:p"),
                               {"p": pid}).one())


def test_rating_average_two_decimals_count_and_cache(rating, make_property, engine, redis_fake):
    pid = make_property(rating="4.70", review_count=23)
    redis_fake.store[f"property:{pid}"] = "{}"
    rating(review(pid, 3))
    assert rating_of(engine, pid) == (Decimal("4.63"), 24, 1)            # (4.70*23+3)/24 = 4.629.. -> 4.63
    assert f"property:{pid}" not in redis_fake.store and redis_fake.store["search_epoch"] == "1"


def test_first_review_sets_rating(rating, make_property, engine):
    pid = make_property(rating=None, review_count=0)
    rating(review(pid, 4))
    assert rating_of(engine, pid)[:2] == (Decimal("4.00"), 1)


def test_duplicate_review_skipped(rating, make_property, engine):
    pid = make_property(rating="5.00", review_count=1)
    ev = review(pid, 1)
    rating(ev)
    rating(ev)
    assert rating_of(engine, pid)[:2] == (Decimal("3.00"), 2)


@pytest.mark.parametrize("bad", [0, 6, "5", 4.5, None, True])
def test_invalid_rating_dlq(rating, make_property, bad):
    ev = review(make_property(), 5)
    data = json.loads(ev.model_dump_json())
    data["payload"]["rating"] = bad
    status, sent = _dlq(rating, "review.created", json.dumps(data).encode())
    assert status == "dlq" and sent[0][1]["error_code"] == "HANDLER_FAILED"


def test_wrong_topic_for_event_type_dlq(rating, make_property):
    ev = review(make_property(), 5)
    status, sent = _dlq(rating, "booking.pending", ev.model_dump_json().encode())
    assert status == "dlq" and sent[0][1]["error_code"] == "ENVELOPE_TOPIC_MISMATCH"


# ---------- out-of-order booking events (furthest state wins) ----------

def state_of(engine, rid):
    with engine.connect() as c:
        row = c.execute(text("SELECT state, last_event FROM property_reservation_states WHERE reservation_id=:r"),
                        {"r": rid}).first()
    return tuple(row) if row else None


def run_sequence(avail, pid, rid, *topics):
    for t in topics:
        extra = {"reason": "no"} if t == "booking.declined" else {}
        avail(booking(t, pid, rid, **extra))


@pytest.mark.parametrize("release", ["booking.cancelled", "booking.declined"])
def test_release_before_pending_no_block(avail, make_property, engine, publisher, release):
    pid, rid = make_property(), str(uuid.uuid4())
    run_sequence(avail, pid, rid, release, "booking.pending")
    assert blocks(engine, pid) == []
    assert state_of(engine, rid) == ("released", release)
    assert version(engine, pid) == 1 and publisher.of("availability.updated") == []


def test_cancelled_then_approved_no_block(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    run_sequence(avail, pid, rid, "booking.cancelled", "booking.approved", "booking.pending")
    assert blocks(engine, pid) == [] and state_of(engine, rid) == ("released", "booking.cancelled")
    assert version(engine, pid) == 1 and publisher.events == []


def test_approved_then_pending_stays_booked(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    run_sequence(avail, pid, rid, "booking.approved", "booking.pending")
    assert [b[0] for b in blocks(engine, pid)] == ["booked"]
    assert state_of(engine, rid) == ("booked", "booking.approved")
    assert version(engine, pid) == 2                                  # only the applied event bumped it
    [ev] = publisher.of("availability.updated")
    assert ev["env"].payload["cause"] == "booking_approved"


def test_pending_approved_pending_stays_booked(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    run_sequence(avail, pid, rid, "booking.pending", "booking.approved")
    late = booking("booking.pending", pid, rid)                       # new event_id/idempotency key, stale state
    avail(late)
    assert [b[0] for b in blocks(engine, pid)] == ["booked"]
    assert version(engine, pid) == 3 and len(publisher.of("availability.updated")) == 2
    with engine.connect() as c:                                       # skipped event still marked processed
        assert c.execute(text("SELECT COUNT(*) FROM property_processed_events WHERE idempotency_key=:k"),
                         {"k": late.idempotency_key}).scalar() == 1


def test_normal_order_still_works_and_released_is_terminal(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    run_sequence(avail, pid, rid, "booking.pending", "booking.approved", "booking.cancelled")
    assert blocks(engine, pid) == [] and version(engine, pid) == 4
    assert [e["env"].payload["cause"] for e in publisher.of("availability.updated")] == \
        ["booking_pending", "booking_approved", "booking_released"]
    run_sequence(avail, pid, rid, "booking.approved", "booking.pending", "booking.declined")
    assert blocks(engine, pid) == [] and version(engine, pid) == 4 and len(publisher.events) == 3
    assert state_of(engine, rid) == ("released", "booking.cancelled")


def test_duplicate_out_of_order_event_is_noop(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    cancel = booking("booking.cancelled", pid, rid)
    avail(cancel)
    avail(cancel)                                                     # redelivery
    assert state_of(engine, rid) == ("released", "booking.cancelled") and publisher.events == []


def test_skipped_event_does_not_touch_other_reservations(avail, make_property, engine):
    pid, r1, r2 = make_property(), str(uuid.uuid4()), str(uuid.uuid4())
    avail(booking("booking.pending", pid, r1, ci=D(30), co=D(32)))
    run_sequence(avail, pid, r2, "booking.cancelled", "booking.pending")
    assert [(b[0], b[2]) for b in blocks(engine, pid)] == [("held", r1)] and version(engine, pid) == 2


# ---------- wrong id types and deleted listings ----------

@pytest.mark.parametrize("field,bad", [("property_id", 0.9), ("property_id", True), ("guest_id", 0.5),
                                       ("guest_id", False)])
def test_float_or_bool_ids_go_to_dlq(avail, make_property, engine, field, bad):
    pid = make_property()
    value = pid + bad if field == "property_id" and isinstance(bad, float) else (
        TEST_GUEST + bad if isinstance(bad, float) else bad)
    ev = booking("booking.pending", pid, str(uuid.uuid4()), **{field: value})
    status, sent = _dlq(avail, "booking.pending", ev.model_dump_json().encode())
    assert status == "dlq" and sent[0][1]["error_code"] == "HANDLER_FAILED"   # int(12.9) is never used as 12
    assert blocks(engine, pid) == [] and version(engine, pid) == 1


@pytest.mark.parametrize("topic", ["booking.pending", "booking.approved"])
def test_held_or_booked_for_deleted_listing_is_skipped(avail, make_property, engine, publisher, topic):
    pid = make_property(status="deleted")
    ev = booking(topic, pid, str(uuid.uuid4()))
    assert _dlq(avail, topic, ev.model_dump_json().encode())[0] == "ok"        # offset committed, no DLQ
    assert blocks(engine, pid) == [] and version(engine, pid) == 1
    assert publisher.of("availability.updated") == []


def test_release_still_applies_after_listing_deleted(avail, make_property, engine, publisher):
    pid, rid = make_property(), str(uuid.uuid4())
    avail(booking("booking.pending", pid, rid))
    with engine.begin() as c:
        c.execute(text("UPDATE properties SET status='deleted' WHERE property_id=:p"), {"p": pid})
    avail(booking("booking.cancelled", pid, rid, cancelled_by="system:cleanup", cancellation_reason="deleted",
                  previous_status="pending_host"))
    assert blocks(engine, pid) == []
    assert publisher.of("availability.updated")[-1]["env"].payload["cause"] == "booking_released"
