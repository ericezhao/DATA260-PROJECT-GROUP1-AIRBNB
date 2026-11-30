"""availability read and update, including the concurrent update test (API doc 7.4, spec 13.3)."""
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app

from .conftest import OTHER_HOST, TEST_GUEST, TEST_HOST, token

H, H2, G = token("host", TEST_HOST), token("host", OTHER_HOST), token("guest", TEST_GUEST)
T = date.today()
D = lambda n: (T + timedelta(days=n)).isoformat()  # noqa: E731


def read(client, pid, who=G, start=None, end=None):
    return client.post("/api/v1/properties/availability",
                       json={"property_id": pid, "start_date": start or D(0), "end_date": end or D(60)}, headers=who)


def upd(client, pid, expected, changes, who=H):
    return client.post("/api/v1/properties/availability/update",
                       json={"property_id": pid, "expected_version": expected, "changes": changes}, headers=who)


@pytest.fixture
def listing(make_property):
    return make_property(blocks=[
        {"start_date": T + timedelta(days=10), "end_date": T + timedelta(days=12), "status": "blocked",
         "source": "host", "note": "Owner stay"},
        {"start_date": T + timedelta(days=18), "end_date": T + timedelta(days=20), "status": "held",
         "source": "booking", "reservation_id": "9b2f6c1e-3d4a-4f5b-8c7d-1e2f3a4b5c6d", "guest_id": 1001},
        {"start_date": T + timedelta(days=200), "end_date": T + timedelta(days=202), "status": "blocked",
         "source": "host"}])


# ---------- read ----------

def test_guest_sees_only_unavailable_ranges(client, listing):
    r = read(client, listing)
    assert r.status_code == 200
    d = r.json()["data"]
    assert list(d) == ["property_id", "start_date", "end_date", "availability_version", "unavailable_ranges"]
    assert d["availability_version"] == 1 and (d["start_date"], d["end_date"]) == (D(0), D(60))
    assert d["unavailable_ranges"] == [{"start_date": D(10), "end_date": D(12), "status": "unavailable"},
                                       {"start_date": D(18), "end_date": D(20), "status": "unavailable"}]


def test_owner_sees_details_other_host_does_not(client, listing):
    ranges = read(client, listing, H).json()["data"]["unavailable_ranges"]
    assert [(x["status"], x["source"]) for x in ranges] == [("blocked", "host"), ("held", "booking")]
    assert set(ranges[0]) == {"availability_id", "start_date", "end_date", "status", "source", "updated_datetime"}
    assert all(set(x) == {"start_date", "end_date", "status"} for x in
               read(client, listing, H2).json()["data"]["unavailable_ranges"])


def test_window_overlap_rules(client, listing):
    got = read(client, listing, start=D(11), end=D(19)).json()["data"]["unavailable_ranges"]
    assert [(x["start_date"], x["end_date"]) for x in got] == [(D(10), D(12)), (D(18), D(20))]
    assert read(client, listing, start=D(12), end=D(18)).json()["data"]["unavailable_ranges"] == []


def test_window_validation(client, listing):
    for start, end in ((D(5), D(5)), (D(5), D(1)), (D(0), D(366))):
        r = read(client, listing, start=start, end=end)
        assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_DATE_RANGE"
    assert read(client, listing, start=D(0), end=D(365)).status_code == 200
    assert client.post("/api/v1/properties/availability", json={"property_id": listing}).status_code == 401


def test_read_visibility(client, make_property):
    for status in ("draft", "inactive"):
        pid = make_property(status=status)
        assert read(client, pid, H).status_code == 200
        assert read(client, pid, G).json()["error"]["code"] == "PROPERTY_NOT_FOUND"
    assert read(client, make_property(status="deleted"), H).status_code == 404
    assert read(client, 999999999).status_code == 404


def test_read_cache_hit_and_invalidated_by_update(client, listing, redis_fake):
    r1, r2 = read(client, listing), read(client, listing, H)
    assert (r1.headers["X-Cache"], r2.headers["X-Cache"]) == ("MISS", "HIT")
    key = f"availability:{listing}:{D(0)}_{D(60)}"
    assert key in redis_fake.store and redis_fake.ttl[key] == 300
    assert upd(client, listing, 1, [{"action": "block", "start_date": D(30), "end_date": D(32)}]).status_code == 200
    assert key not in redis_fake.store
    r3 = read(client, listing)
    assert r3.headers["X-Cache"] == "MISS" and r3.json()["data"]["availability_version"] == 2
    assert len(r3.json()["data"]["unavailable_ranges"]) == 3


def test_read_redis_down_bypass(client, listing, redis_fake):
    redis_fake.down = True
    r = read(client, listing)
    assert r.status_code == 200 and r.headers["X-Cache"] == "BYPASS"


# ---------- update ----------

def test_block_and_unblock_atomic_success(client, listing, publisher, engine, redis_fake):
    owner = read(client, listing, H).json()["data"]["unavailable_ranges"]
    host_block = owner[0]["availability_id"]
    r = upd(client, listing, 1, [{"action": "block", "start_date": D(24), "end_date": D(27), "note": "Family visit"},
                                 {"action": "unblock", "availability_id": host_block}])
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert list(d) == ["property_id", "availability_version", "updated_datetime", "blocks"]
    assert d["availability_version"] == 2
    [blk] = d["blocks"]
    assert (blk["start_date"], blk["end_date"], blk["status"], blk["source"]) == (D(24), D(27), "blocked", "host")
    [ev] = publisher.of("availability.updated")
    assert ev["key"] == str(listing)
    assert ev["env"].payload == {"property_id": listing, "availability_version": 2, "cause": "host_update",
                                 "unavailable_ranges": [{"start_date": D(18), "end_date": D(20)},
                                                        {"start_date": D(24), "end_date": D(27)},
                                                        {"start_date": D(200), "end_date": D(202)}]}
    assert ev["env"].entity.entity_type == "availability"
    assert redis_fake.store["search_epoch"] == "2"          # 1 from the startup flush, +1 here
    with engine.connect() as c:
        assert c.execute(text("SELECT availability_version FROM properties WHERE property_id=:p"),
                         {"p": listing}).scalar() == 2
        assert c.execute(text("SELECT note FROM availability_blocks WHERE availability_id=:a"),
                         {"a": blk["availability_id"]}).scalar() == "Family visit"


def test_stale_expected_version_409(client, listing):
    assert upd(client, listing, 1, [{"action": "block", "start_date": D(30), "end_date": D(31)}]).status_code == 200
    r = upd(client, listing, 1, [{"action": "block", "start_date": D(40), "end_date": D(41)}])
    assert r.status_code == 409 and r.json()["error"]["code"] == "AVAILABILITY_VERSION_CONFLICT"
    assert r.json()["error"]["fields"] == {"current_version": 2}


def _version_and_count(engine, pid):
    with engine.connect() as c:
        return (c.execute(text("SELECT availability_version FROM properties WHERE property_id=:p"), {"p": pid}).scalar(),
                c.execute(text("SELECT COUNT(*) FROM availability_blocks WHERE property_id=:p"), {"p": pid}).scalar())


def test_block_overlapping_held_409_and_rollback(client, listing, engine, publisher):
    r = upd(client, listing, 1, [{"action": "block", "start_date": D(30), "end_date": D(31)},
                                 {"action": "block", "start_date": D(19), "end_date": D(22)}])
    assert r.status_code == 409 and r.json()["error"]["code"] == "OVERLAPS_RESERVATION"
    assert _version_and_count(engine, listing) == (1, 3)          # nothing applied, version not bumped
    assert publisher.events == []


def test_unblock_booking_block_409(client, listing):
    held = read(client, listing, H).json()["data"]["unavailable_ranges"][1]
    r = upd(client, listing, 1, [{"action": "unblock", "availability_id": held["availability_id"]}])
    assert r.status_code == 409 and r.json()["error"]["code"] == "OVERLAPS_RESERVATION"


def test_unblock_unknown_or_other_listing_404(client, listing, make_property, engine):
    other = make_property(blocks=[{"start_date": T + timedelta(days=5), "end_date": T + timedelta(days=6),
                                   "status": "blocked", "source": "host"}])
    with engine.connect() as c:
        foreign = c.execute(text("SELECT availability_id FROM availability_blocks WHERE property_id=:p"),
                            {"p": other}).scalar()
    for aid in (foreign, 999999999):
        r = upd(client, listing, 1, [{"action": "unblock", "availability_id": aid}])
        assert r.status_code == 404 and r.json()["error"]["code"] == "AVAILABILITY_NOT_FOUND"
    assert _version_and_count(engine, listing) == (1, 3)


@pytest.mark.parametrize("change,field", [
    ({"action": "block", "start_date": D(-1), "end_date": D(2)}, "changes.0.start_date"),
    ({"action": "block", "start_date": D(5), "end_date": D(5)}, "changes.0.end_date"),
    ({"action": "block", "start_date": D(5), "end_date": D(400)}, "changes.0.end_date"),
])
def test_block_date_validation_422(client, listing, change, field):
    r = upd(client, listing, 1, [change])
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_DATE_RANGE"
    assert list(r.json()["error"]["fields"]) == [field]


def test_update_body_validation(client, listing):
    for changes in ([], [{"action": "move"}], [{"action": "unblock"}],
                    [{"action": "block", "start_date": D(1), "end_date": D(2), "extra": 1}]):
        assert upd(client, listing, 1, changes).status_code == 422


def test_update_authz(client, listing, make_property):
    r = upd(client, listing, 1, [{"action": "block", "start_date": D(30), "end_date": D(31)}], H2)
    assert r.json()["error"]["code"] == "NOT_PROPERTY_OWNER"
    r = upd(client, listing, 1, [{"action": "block", "start_date": D(30), "end_date": D(31)}], G)
    assert r.json()["error"]["code"] == "ROLE_FORBIDDEN"
    r = upd(client, make_property(status="deleted"), 1, [{"action": "block", "start_date": D(30), "end_date": D(31)}])
    assert r.json()["error"]["code"] == "PROPERTY_NOT_FOUND"


def test_update_broker_down_rolls_back(client, listing, publisher, engine):
    publisher.fail = True
    r = upd(client, listing, 1, [{"action": "block", "start_date": D(30), "end_date": D(31)}])
    assert r.status_code == 503 and r.json()["error"]["code"] == "BROKER_UNAVAILABLE"
    assert _version_and_count(engine, listing) == (1, 3)


# ---------- concurrency (spec 13.3) ----------

def _race(pid, n):
    barrier, results = threading.Barrier(n), [None] * n

    def worker(i):
        with TestClient(app) as c:
            barrier.wait()
            results[i] = upd(c, pid, 1, [{"action": "block", "start_date": D(40 + 2 * i), "end_date": D(41 + 2 * i),
                                          "note": f"writer {i}"}])
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_two_simultaneous_updates_exactly_one_wins(client, listing, engine):
    results = _race(listing, 2)
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    loser = next(r for r in results if r.status_code == 409)
    assert loser.json()["error"] == {"code": "AVAILABILITY_VERSION_CONFLICT", "message": loser.json()["error"]["message"],
                                     "fields": {"current_version": 2}}
    assert _version_and_count(engine, listing) == (2, 4)            # one block added, version 1 -> 2


def test_eight_simultaneous_updates_exactly_one_wins(client, listing, engine):
    results = _race(listing, 8)
    assert sorted(r.status_code for r in results) == [200] + [409] * 7
    assert _version_and_count(engine, listing) == (2, 4)
