"""No stale cache entries (spec 13.9, API doc 7.1 "stale prices are never served after a successful update").

* A read that loaded the old row before a write committed cannot write it back after the invalidation
  (per-listing counter property_inval:{id} + conditional write).
* Invalidations missed while Redis was down are replayed when it answers again.
* API and worker startup drop detail/availability entries and bump search_epoch.
* A redelivered (duplicate) booking event still invalidates.
"""
import time
import uuid
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.cache import invalidation
from app.cache.redis_cache import SET_IF_UNCHANGED, PropertyCache, counter_key
from app.database.session import session_factory
from app.services import availability as avail_svc
from app.services import properties as prop_svc
from app.workers import handlers
from app.workers.handlers import AVAILABILITY_GROUP, make_handler
from shared.kafka import new_event

from .conftest import TEST_GUEST, TEST_HOST, token

T = date.today()
D = lambda n: (T + timedelta(days=n)).isoformat()  # noqa: E731
HOST, GUEST = token("host", TEST_HOST), token("guest", TEST_GUEST)


def get(client, pid):
    r = client.post("/api/v1/properties/get", json={"property_id": pid}, headers=GUEST)
    assert r.status_code == 200, r.text
    return r.headers["X-Cache"], r.json()["data"]


def avail(client, pid):
    r = client.post("/api/v1/properties/availability",
                    json={"property_id": pid, "start_date": D(0), "end_date": D(90)}, headers=HOST)
    assert r.status_code == 200, r.text
    return r.headers["X-Cache"], r.json()["data"]


def update_price(client, pid, version, price):
    r = client.post("/api/v1/properties/update", json={"property_id": pid, "version": version,
                                                       "nightly_price": price}, headers=HOST)
    assert r.status_code == 200, r.text


# ---------- a read racing a write ----------

def test_detail_read_racing_update_does_not_recache_old_price(client, make_property, redis_fake, hosts, monkeypatch):
    pid = make_property(nightly_price="189.00")
    original = prop_svc.repo.get_property

    def slow_read(db, property_id):
        row = original(db, property_id)                # the reader holds the OLD row ...
        row.amenities, row.photos
        update_price(client, pid, 1, "99.00")          # ... while an update commits and invalidates
        return row

    monkeypatch.setattr(prop_svc.repo, "get_property", slow_read)
    with session_factory()() as db:
        prop_svc.load_shared_detail(db, PropertyCache(redis_fake), hosts, pid)
    monkeypatch.setattr(prop_svc.repo, "get_property", original)
    assert f"property:{pid}" not in redis_fake.store          # the conditional write was refused
    status, data = get(client, pid)
    assert (status, data["nightly_price"], data["version"]) == ("MISS", "99.00", 2)
    assert get(client, pid)[0] == "HIT"                        # normal caching still works


def test_availability_read_racing_host_block_does_not_recache_old_calendar(client, make_property, monkeypatch):
    pid = make_property()
    original = avail_svc._load_window

    def slow_load(db, property_id, start, end):
        old = original(db, property_id, start, end)
        r = client.post("/api/v1/properties/availability/update", headers=HOST, json={
            "property_id": pid, "expected_version": 1,
            "changes": [{"action": "block", "start_date": D(10), "end_date": D(12)}]})
        assert r.status_code == 200, r.text
        return old

    monkeypatch.setattr(avail_svc, "_load_window", slow_load)
    avail(client, pid)
    monkeypatch.setattr(avail_svc, "_load_window", original)
    status, data = avail(client, pid)
    assert (status, data["availability_version"], len(data["unavailable_ranges"])) == ("MISS", 2, 1)


def test_conditional_write_lua_on_real_redis():
    """The Lua script itself (the fake only mimics it). Skipped when the Docker Redis is not reachable."""
    from app.database.connection import get_redis
    r = get_redis()
    try:
        r.ping()
    except Exception:  # noqa: BLE001
        pytest.skip("Redis not reachable")
    pid = f"test-{uuid.uuid4().hex}"
    ck, key = counter_key(pid), f"property:{pid}"
    try:
        assert r.eval(SET_IF_UNCHANGED, 2, ck, key, "", '{"a":1}', 60) == 1        # no counter yet: written
        assert r.get(key) == '{"a":1}' and 0 < r.ttl(key) <= 60
        r.incr(ck)                                                                 # an invalidation happened
        assert r.eval(SET_IF_UNCHANGED, 2, ck, key, "", '{"a":2}', 60) == 0        # reader saw no counter
        assert r.eval(SET_IF_UNCHANGED, 2, ck, key, "1", '{"a":3}', 60) == 1       # reader saw counter 1
        assert r.get(key) == '{"a":3}'
    finally:
        r.delete(ck, key)


# ---------- Redis down during the invalidation ----------

def test_update_while_redis_down_is_replayed_when_redis_is_back(client, make_property, redis_fake):
    pid = make_property(nightly_price="189.00")
    assert get(client, pid)[0] == "MISS"
    redis_fake.down = True
    update_price(client, pid, 1, "99.00")              # MySQL committed; invalidation remembered
    assert invalidation.pending()[0] == {pid}
    redis_fake.down = False
    status, data = get(client, pid)                    # the first Redis call replays before reading
    assert (status, data["nightly_price"]) == ("MISS", "99.00")
    assert invalidation.pending() == (set(), False)


def test_search_epoch_bump_missed_while_down_is_replayed(client, make_property, redis_fake):
    pid = make_property(nightly_price="189.00")
    body = {"location": make_property.city, "search_strategy": "cached"}
    assert client.post("/api/v1/properties/search", json=body, headers=GUEST).json()["data"]["items"][0][
        "nightly_price"] == "189.00"
    epoch = int(redis_fake.store["search_epoch"])
    redis_fake.down = True
    update_price(client, pid, 1, "99.00")
    redis_fake.down = False
    r = client.post("/api/v1/properties/search", json=body, headers=GUEST)
    assert (r.headers["X-Cache"], r.json()["data"]["items"][0]["nightly_price"]) == ("MISS", "99.00")
    assert int(redis_fake.store["search_epoch"]) == epoch + 2       # replayed bump + the extra one


def test_replay_keeps_what_is_left_if_redis_fails_again(redis_fake):
    cache = PropertyCache(redis_fake)
    redis_fake.down = True
    invalidation.invalidate_listing(cache, 1)
    invalidation.invalidate_availability(cache, 2)
    assert invalidation.pending()[0] == {1, 2}
    invalidation.replay_pending(cache)                 # still down: nothing lost
    assert invalidation.pending()[0] == {1, 2}
    redis_fake.down = False
    redis_fake.store.update({"property:1": "{}", "property:2": "{}", "availability:2:w": "{}"})
    invalidation.replay_pending(cache)
    assert invalidation.pending() == (set(), False)
    assert not any(k.startswith(("property:", "availability:")) for k in redis_fake.store)
    assert redis_fake.store["property_inval:1"] == "1" and redis_fake.store["search_epoch"] == "3"


# ---------- startup flush ----------

def test_startup_flush_drops_detail_and_availability_and_bumps_epoch(redis_fake):
    redis_fake.store.update({"property:5": "{}", "availability:5:a_b": "{}", "search:0:x": "{}",
                             "property_inval:5": "3", "ratelimit:guest:1:1": "4"})
    invalidation.flush_on_startup(PropertyCache(redis_fake))
    assert set(redis_fake.store) == {"search:0:x", "property_inval:5", "ratelimit:guest:1:1", "search_epoch"}
    assert redis_fake.store["search_epoch"] == "1"


def test_startup_flush_while_redis_down_runs_when_it_is_back(redis_fake):
    cache = PropertyCache(redis_fake)
    redis_fake.down = True
    invalidation.flush_on_startup(cache)
    assert invalidation.pending() == (set(), True)
    redis_fake.down = False
    redis_fake.store["property:7"] = '{"stale": true}'
    assert cache.get_json("property:7") is None        # flushed before the first read is served
    assert invalidation.pending() == (set(), False)


def test_api_startup_flushes(engine, redis_fake, publisher, hosts):
    from fastapi.testclient import TestClient
    from app.cache.redis_cache import get_cache
    from app.main import app
    redis_fake.store["property:123"] = '{"stale": true}'
    app.dependency_overrides[get_cache] = lambda: PropertyCache(redis_fake)
    try:
        with TestClient(app):
            assert "property:123" not in redis_fake.store and redis_fake.store["search_epoch"] == "1"
    finally:
        app.dependency_overrides.clear()


# ---------- consumer redelivery ----------

def test_redelivery_after_crash_still_invalidates(client, make_property, redis_fake, publisher, engine,
                                                  monkeypatch):
    pid, rid = make_property(), str(uuid.uuid4())
    assert avail(client, pid)[0] == "MISS"
    ev = new_event("booking.pending", source_service="booking-worker", actor_id=f"guest:{TEST_GUEST}",
                   entity_type="reservation", entity_id=rid, trace_id=str(uuid.uuid4()),
                   payload={"reservation_id": rid, "property_id": pid, "guest_id": TEST_GUEST,
                            "host_id": TEST_HOST, "check_in": D(30), "check_out": D(33)})
    handle = make_handler(session_factory(), AVAILABILITY_GROUP, PropertyCache(redis_fake), publisher)
    real_after = handlers.after_commit

    def crash(*a, **k):
        raise KeyboardInterrupt("worker killed after the commit, before invalidation and the offset commit")

    monkeypatch.setattr(handlers, "after_commit", crash)
    with pytest.raises(KeyboardInterrupt):
        handle(ev)
    monkeypatch.setattr(handlers, "after_commit", real_after)
    try:
        handle(ev)                                      # redelivered: skipped as duplicate, but invalidates
        status, data = avail(client, pid)
        assert status == "MISS" and len(data["unavailable_ranges"]) == 1
        with engine.connect() as c:                     # and still applied only once
            assert c.execute(text("SELECT COUNT(*) FROM availability_blocks WHERE property_id=:p"),
                             {"p": pid}).scalar() == 1
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM property_processed_events WHERE idempotency_key=:k"),
                      {"k": ev.idempotency_key})
            c.execute(text("DELETE FROM property_reservation_states WHERE reservation_id=:r"), {"r": rid})


# ---------- host lookup ----------

def test_failed_host_lookup_is_remembered_30_s(monkeypatch):
    from app.services import hosts as hosts_mod
    calls = []
    monkeypatch.setattr(hosts_mod.HostDirectory, "_failed", {})
    directory = hosts_mod.HostDirectory()
    monkeypatch.setattr(directory, "_fetch", lambda host_id, trace_id: calls.append(host_id))   # returns None
    clock = [1000.0]
    monkeypatch.setattr(hosts_mod, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    assert directory.lookup(501) is None and directory.lookup(501) is None
    assert calls == [501]                               # second lookup answered from memory
    clock[0] += 30.1
    directory.lookup(501)
    assert calls == [501, 501]                          # retried after 30 s
    monkeypatch.setattr(directory, "_fetch", lambda host_id, trace_id: {"host_id": host_id})
    clock[0] += 31
    assert directory.lookup(501) == {"host_id": 501} and 501 not in hosts_mod.HostDirectory._failed
    assert hosts_mod.settings.user_service_timeout_s == 1.0
