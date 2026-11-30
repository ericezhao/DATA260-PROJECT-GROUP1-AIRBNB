#!/usr/bin/env python3
"""Kafka broker unavailable on publish (API doc 14: "API returns 503 BROKER_UNAVAILABLE and stores nothing").

    PYTHONPATH=. .venv/bin/python backend/property-service/experiments/broker_down_check.py

LOCAL DOCKER ONLY: stops the Kafka container (data260-g1-kafka), calls /properties/create and
/properties/update, checks 503 BROKER_UNAVAILABLE and that MySQL is unchanged, starts Kafka again (always,
in a finally block), waits until the container is healthy, then shows a normal create succeeding and its
property.created event on the topic. The listing created at the end is removed and properties.AUTO_INCREMENT
is reset. Output is printed and saved to results/broker_down_check.txt.
"""
import json
import subprocess
import time
from datetime import datetime, timezone

from common import (RESULTS, SETTINGS, client, command_line, dataset, machine, mysql, require_rate_limit_room,
                    reset_property_auto_increment)

KAFKA = "data260-g1-kafka"
HOST = 501
LINES: list[str] = []


def out(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3] + "Z"


def health() -> str:
    return subprocess.run(["docker", "inspect", "-f", "{{.State.Status}} / {{.State.Health.Status}}", KAFKA],
                          capture_output=True, text=True).stdout.strip()


def db_state(pid_watch: int = 1) -> dict:
    with mysql() as c:
        cur = c.cursor()
        cur.execute("SELECT COUNT(*), COALESCE(MAX(property_id),0) FROM properties")
        n, mx = cur.fetchone()
        cur.execute("SELECT nightly_price, version, updated_datetime FROM properties WHERE property_id=%s", (pid_watch,))
        price, version, updated = cur.fetchone()
        cur.execute("SELECT COUNT(*) FROM properties WHERE title LIKE 'Broker check%%'")
        probe = cur.fetchone()[0]
    return {"properties": n, "max_property_id": mx, f"property_{pid_watch}": {"nightly_price": str(price),
            "version": version, "updated_datetime": str(updated)}, "rows_titled_broker_check": probe}


BODY = {"title": "Broker check listing", "description": "Created by broker_down_check.py.", "property_type": "condo",
        "address": {"line1": "1 Broker Way", "city": "San Jose", "state": "CA", "postal_code": "95113"},
        "location": {"lat": 37.33, "lng": -121.89}, "capacity": 2, "bedrooms": 1, "bathrooms": 1,
        "nightly_price": "150.00", "status": "active"}


def call(h, action, body):
    t = time.perf_counter()
    r = h.post(f"/api/v1/properties/{action}", json=body)
    return r, round((time.perf_counter() - t) * 1000)


def main():
    require_rate_limit_room(10)
    out("=== Kafka broker down on publish (API doc 14) ===")
    out(f"run at  : {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}")
    out(f"command : {command_line()}")
    out(f"dataset : {json.dumps(dataset())}")
    out(f"machine : {json.dumps(machine())}")
    created_id = None
    with client(HOST, "host") as h:
        r = h.post("/api/v1/properties/get", json={"property_id": 1})
        version = r.json()["data"]["version"]
        price = r.json()["data"]["nightly_price"]
        out(f"\n[{now()}] Kafka before: {health()}")
        before = db_state()
        out(f"[{now()}] MySQL before: {json.dumps(before)}")
        try:
            subprocess.run(["docker", "stop", KAFKA], check=True, capture_output=True)
            out(f"[{now()}] docker stop {KAFKA} -> {health()}")

            r, ms = call(h, "create", BODY)
            out(f"\n[{now()}] POST /api/v1/properties/create  -> HTTP {r.status_code} in {ms} ms")
            out(f"    {r.text}")
            assert r.status_code == 503 and r.json()["error"]["code"] == "BROKER_UNAVAILABLE", r.text

            upd = {"property_id": 1, "version": version, "nightly_price": f"{float(price) + 1:.2f}"}
            r, ms = call(h, "update", upd)
            out(f"[{now()}] POST /api/v1/properties/update {json.dumps(upd)} -> HTTP {r.status_code} in {ms} ms")
            out(f"    {r.text}")
            assert r.status_code == 503 and r.json()["error"]["code"] == "BROKER_UNAVAILABLE", r.text

            after = db_state()
            out(f"\n[{now()}] MySQL after : {json.dumps(after)}")
            same = after == before
            out(f"    nothing stored: {same} (row count, max id, property 1 price/version/updated_datetime unchanged; "
                f"no 'Broker check' row)")
            assert same
        finally:
            subprocess.run(["docker", "start", KAFKA], check=True, capture_output=True)
            out(f"\n[{now()}] docker start {KAFKA}")
            for _ in range(90):
                if health().endswith("healthy") and not health().endswith("unhealthy"):
                    break
                time.sleep(1)
            out(f"[{now()}] Kafka after : {health()}")

        r, ms = None, 0
        for attempt in range(1, 6):                     # the producer reconnects on the next publish
            r, ms = call(h, "create", BODY)
            if r.status_code == 201:
                break
            out(f"[{now()}] create attempt {attempt} while the broker finishes starting -> HTTP {r.status_code}")
            time.sleep(3)
        out(f"\n[{now()}] POST /api/v1/properties/create  -> HTTP {r.status_code} in {ms} ms")
        out(f"    {r.text}")
        assert r.status_code == 201, r.text
        created_id = r.json()["data"]["property_id"]

    from kafka import KafkaConsumer
    cons = KafkaConsumer("property.created", bootstrap_servers=SETTINGS.kafka_bootstrap_servers,
                         auto_offset_reset="earliest", enable_auto_commit=False, consumer_timeout_ms=8000, group_id=None)
    found = [m for m in cons if m.key == str(created_id).encode()]
    cons.close()
    if found:
        m = found[-1]
        out(f"[{now()}] property.created on Kafka: partition {m.partition} offset {m.offset} key {m.key.decode()}")
        out(f"    payload {json.dumps(json.loads(m.value)['payload'])}")
    else:
        out(f"[{now()}] property.created for {created_id} NOT found on the topic")
    with mysql() as c:
        c.cursor().execute("DELETE FROM properties WHERE property_id=%s", (created_id,))
    out(f"\ncleanup: listing {created_id} removed; properties AUTO_INCREMENT reset to {reset_property_auto_increment()}")
    out("RESULT: PASS" if found else "RESULT: FAIL (event missing)")
    (RESULTS / "broker_down_check.txt").write_text("\n".join(LINES) + "\n")
    print("\nWrote results/broker_down_check.txt")


if __name__ == "__main__":
    main()
