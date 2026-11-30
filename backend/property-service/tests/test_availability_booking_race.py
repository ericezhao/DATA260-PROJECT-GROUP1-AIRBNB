"""Host block vs booking hold race (real MySQL).

A booking hold is written to booking-service's reservation_nights first and mirrored into availability_blocks
only later by the booking.pending consumer. availability/update must also refuse nights held in
reservation_nights (409 OVERLAPS_RESERVATION), including a hold still in flight.

The booking side is mimicked with raw SQL in the order agreed with the Booking owner:
READ COMMITTED -> properties row FOR SHARE -> plain SELECT of host blocks -> INSERT reservation_nights -> COMMIT.
The properties row lock serializes same-listing work; no gap locks are taken, so different listings never deadlock.
"""
import random
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.main import app
from app.repositories import availability as avail_repo
from app.services import availability as avail_svc

from .conftest import TEST_HOST, token

HOST = token("host", TEST_HOST)
T = date.today()
D = lambda n: T + timedelta(days=n)  # noqa: E731


@pytest.fixture
def booking(engine):
    """Booking-style transactions; every reservation they write is deleted afterwards."""
    rids: list[str] = []

    def hold(pid, start, end, *, locked=None, sleep=0.0, pause=0.0):
        """Returns True if the nights were held, False if a host block was in the way."""
        rid = str(uuid.uuid4())
        with engine.connect().execution_options(isolation_level="READ COMMITTED") as c:
            tx = c.begin()
            c.execute(text("SELECT property_id FROM properties WHERE property_id = :p FOR SHARE"), {"p": pid})
            if locked is not None:
                locked.set()
            if c.execute(text("SELECT 1 FROM availability_blocks WHERE property_id = :p AND source = 'host' "
                              "AND start_date < :e AND end_date > :s LIMIT 1"),
                         {"p": pid, "s": start, "e": end}).first():
                tx.rollback()
                return False
            time.sleep(pause)                         # worker work between the check and the insert
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            rids.append(rid)
            c.execute(text("INSERT INTO reservations (reservation_id, property_id, guest_id, host_id, check_in, "
                           "check_out, guest_count, booking_datetime, status, trace_id, created_at, updated_at) "
                           "VALUES (:r, :p, 99001, :h, :s, :e, 1, :n, 'processing', :t, :n, :n)"),
                      {"r": rid, "p": pid, "h": TEST_HOST, "s": start, "e": end, "n": now, "t": str(uuid.uuid4())})
            nights = [start + timedelta(days=i) for i in range((end - start).days)]
            c.execute(text("INSERT INTO reservation_nights (reservation_id, night_date, property_id) "
                           "VALUES (:r, :d, :p)"), [{"r": rid, "d": d, "p": pid} for d in nights])
            time.sleep(sleep)
            tx.commit()
            return True

    yield hold
    with engine.begin() as c:
        for rid in rids:
            c.execute(text("DELETE FROM reservation_nights WHERE reservation_id = :r"), {"r": rid})
            c.execute(text("DELETE FROM reservations WHERE reservation_id = :r"), {"r": rid})


def block(c, pid, version, start, end):
    return c.post("/api/v1/properties/availability/update", headers=HOST, json={
        "property_id": pid, "expected_version": version,
        "changes": [{"action": "block", "start_date": start.isoformat(), "end_date": end.isoformat()}]})


def host_blocks(engine, pid):
    with engine.connect() as c:
        return c.execute(text("SELECT start_date, end_date FROM availability_blocks "
                              "WHERE property_id = :p AND source = 'host'"), {"p": pid}).all()


def held_nights(engine, pid):
    with engine.connect() as c:
        return [r[0] for r in c.execute(text("SELECT night_date FROM reservation_nights WHERE property_id = :p "
                                             "ORDER BY night_date"), {"p": pid})]


def version(engine, pid):
    with engine.connect() as c:
        return c.execute(text("SELECT availability_version FROM properties WHERE property_id = :p"),
                         {"p": pid}).scalar()


def assert_overlaps(r, night):
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "OVERLAPS_RESERVATION"
    assert err["fields"] == {"changes.0": f"Overlaps a guest reservation on {night.isoformat()}."}


# a. booking committed first
def test_block_on_committed_hold_is_refused(client, make_property, booking, engine):
    pid = make_property()
    assert booking(pid, D(20), D(23))
    r = block(client, pid, 1, D(21), D(25))
    assert_overlaps(r, D(21))
    assert host_blocks(engine, pid) == [] and version(engine, pid) == 1      # rolled back


# b. booking in flight when the host update starts
def test_block_waits_for_in_flight_hold_then_is_refused(client, make_property, booking, engine):
    pid = make_property()
    locked, done = threading.Event(), {}
    a = threading.Thread(target=lambda: done.update(ok=booking(pid, D(30), D(33), locked=locked, sleep=0.5),
                                                    at=time.monotonic()))
    a.start()
    assert locked.wait(5)
    r = block(client, pid, 1, D(31), D(32))
    returned = time.monotonic()
    a.join()
    assert done["ok"] is True
    assert returned >= done["at"]                     # B waited for A's commit
    assert_overlaps(r, D(31))
    assert host_blocks(engine, pid) == []


# c. host update first; the booking waits on the properties row and then sees the host block
def test_hold_waits_for_host_block_then_backs_off(client, make_property, booking, engine, monkeypatch):
    pid = make_property()
    real, locked = avail_repo.compare_and_increment, threading.Event()

    def slow_cai(db, property_id, expected):
        n = real(db, property_id, expected)
        locked.set()
        time.sleep(0.5)
        return n

    monkeypatch.setattr(avail_repo, "compare_and_increment", slow_cai)
    out = {}
    a = threading.Thread(target=lambda: out.update(r=block(client, pid, 1, D(40), D(43))))
    a.start()
    assert locked.wait(5)
    assert booking(pid, D(41), D(42)) is False
    a.join()
    assert out["r"].status_code == 200, out["r"].text
    assert host_blocks(engine, pid) == [(D(40), D(43))]
    assert held_nights(engine, pid) == []


# d. stress: host update and booking hold start together on overlapping dates
def test_host_block_and_hold_race_has_one_winner(client, make_property, booking, engine):
    pid, rng = make_property(), random.Random(260)
    with TestClient(app) as host_client:
        for i in range(30):
            base = 50 + 10 * i
            hs = base + rng.randint(0, 3)
            he = hs + rng.randint(1, 4)
            bs = rng.randint(max(base, hs - 3), he - 1)          # overlaps [hs, he)
            be = max(bs, hs) + rng.randint(1, 4)                 # ends after hs
            barrier, out = threading.Barrier(2), {}
            v = version(engine, pid)

            def host():
                barrier.wait()
                out["r"] = block(host_client, pid, v, D(hs), D(he))

            def guest():
                barrier.wait()
                out["held"] = booking(pid, D(bs), D(be))

            threads = [threading.Thread(target=host), threading.Thread(target=guest)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            host_won = out["r"].status_code == 200
            assert host_won != out["held"], (i, out["r"].text, out["held"])
            if not host_won:
                assert out["r"].json()["error"]["code"] == "OVERLAPS_RESERVATION", out["r"].text
            blocked = {D(hs) + timedelta(days=k) for k in range(he - hs)} if host_won else set()
            assert not blocked & set(held_nights(engine, pid))
            assert len([b for b in host_blocks(engine, pid) if b[0] == D(hs)]) == int(host_won)


# isolation level actually in effect inside availability/update
def test_update_runs_at_read_committed(client, make_property, engine, monkeypatch):
    pid, seen = make_property(), []
    real = avail_repo.first_reservation_night

    def spy(db, *a):
        seen.append(db.execute(text("SELECT @@transaction_isolation")).scalar())
        return real(db, *a)

    monkeypatch.setattr(avail_repo, "first_reservation_night", spy)
    assert block(client, pid, 1, D(5), D(6)).status_code == 200
    assert seen == ["READ-COMMITTED"]
    with engine.connect() as c:                       # the pooled connection is back to the default afterwards
        assert c.execute(text("SELECT @@transaction_isolation")).scalar() == "REPEATABLE-READ"


def _mysql_code(exc):
    return exc.orig.args[0] if isinstance(exc, DBAPIError) and exc.orig is not None and exc.orig.args else repr(exc)


# e. different listings next to each other in the index never block or deadlock each other
def test_booking_and_host_block_on_neighbour_listings_never_deadlock(client, make_property, booking, engine,
                                                                     monkeypatch):
    b_pid, a_pid = make_property(), make_property()
    assert a_pid == b_pid + 1                         # neighbours in the (property_id, ...) indexes
    errors, real_update = [], avail_svc.update

    def update_recording_mysql_errors(*a, **k):      # the API answers 500; keep the MySQL code (e.g. 1213)
        try:
            return real_update(*a, **k)
        except DBAPIError as exc:
            errors.append(("host mysql", _mysql_code(exc)))
            raise

    monkeypatch.setattr(avail_svc, "update", update_recording_mysql_errors)
    with TestClient(app) as host_client:
        for i in range(30):
            barrier, out = threading.Barrier(2), {}
            # B's blocks go forwards and A's nights backwards, so with gap locks (the old FOR SHARE design) each
            # side's read would lock the gap the other one inserts into: B's read the gap before A's first night,
            # A's read the gap after B's last block -> 1213.
            v, b_day, a_day = version(engine, b_pid), 20 + 3 * i, 20 + 3 * (29 - i)

            def guest():
                barrier.wait()
                try:
                    out["held"] = booking(a_pid, D(a_day), D(a_day + 2), pause=0.05)
                except Exception as exc:  # noqa: BLE001
                    errors.append(("booking", i, _mysql_code(exc)))

            def host():
                barrier.wait()
                try:
                    out["r"] = block(host_client, b_pid, v, D(b_day), D(b_day + 2))
                except Exception as exc:  # noqa: BLE001
                    errors.append(("host", i, _mysql_code(exc)))

            threads = [threading.Thread(target=guest), threading.Thread(target=host)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if "r" in out and out["r"].status_code != 200:
                errors.append(("host", i, out["r"].status_code, out["r"].text[:200]))
            if out.get("held") is False:
                errors.append(("booking", i, "refused"))
    assert [e for e in errors if 1213 in e] == [], errors          # no deadlock
    assert errors == [], errors                                     # no other failure or refusal
    assert len(held_nights(engine, a_pid)) == 60 and len(host_blocks(engine, b_pid)) == 30
