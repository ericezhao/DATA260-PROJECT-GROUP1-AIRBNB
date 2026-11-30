#!/usr/bin/env python3
"""Concurrent availability updates (spec 13.3, API doc 7.4 / 14 / 17).

    PYTHONPATH=. .venv/bin/python backend/property-service/experiments/availability_conflict.py \\
        [--trials 20] [--writers 2 5 10]

Uses a dedicated listing created through POST /properties/create (host 501) and hard-deleted at the end.
  A. Race: for each trial, W writers read the same availability_version and send
     /properties/availability/update with that expected_version at the same instant (threading.Barrier).
     Expected: exactly one 200 and W-1 409 AVAILABILITY_VERSION_CONFLICT carrying current_version; the
     version rises by exactly 1 per trial and only the winner's block exists.
  B. Retry policy: losers re-read and retry (max 5 attempts). Every change is applied exactly once,
     serialized as consecutive versions (ordering = commit order).
  C. Stale read vs booking: the host reads the calendar, then a booking.pending event (published to Kafka,
     applied by the property-availability-sync worker) bumps the version; the host's write with the stale
     version gets 409, and a block on the held dates gets 409 OVERLAPS_RESERVATION after re-reading.
     Needs the worker: cd backend/property-service && PYTHONPATH=.:../.. ../../.venv/bin/python -m app.workers
Writes results/availability_conflict*.csv, availability_conflict.png, availability_conflict_run.json.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import date, timedelta

from common import (require_rate_limit_room, HERE, REPO, client, header, mysql, plt, print_table, reset_property_auto_increment,
                    save_context, write_csv)

HOST = 501
T0 = date.today() + timedelta(days=60)


def d(n: int) -> str:
    return (T0 + timedelta(days=n)).isoformat()


def create_listing(h) -> int:
    r = h.post("/api/v1/properties/create", json={
        "title": "Conflict experiment listing", "description": "Created and removed by availability_conflict.py.",
        "property_type": "apartment",
        "address": {"line1": "1 Experiment Way", "city": "Experimentville", "state": "CA", "postal_code": "95113"},
        "location": {"lat": 37.33, "lng": -121.89}, "capacity": 2, "bedrooms": 1, "bathrooms": 1,
        "nightly_price": "120.00", "status": "active"})
    assert r.status_code == 201, r.text
    return r.json()["data"]["property_id"]


def version(h, pid) -> int:
    r = h.post("/api/v1/properties/availability", json={"property_id": pid, "start_date": date.today().isoformat(),
                                                        "end_date": (date.today() + timedelta(days=365)).isoformat()})
    return r.json()["data"]["availability_version"]


def block_count(pid) -> int:
    with mysql() as c:
        cur = c.cursor()
        cur.execute("SELECT COUNT(*) FROM availability_blocks WHERE property_id=%s", (pid,))
        return cur.fetchone()[0]


def race(pid: int, writers: int, trial: int, slot: int) -> dict:
    with client(HOST, "host") as h:
        expected = version(h, pid)
    before_blocks = block_count(pid)
    barrier = threading.Barrier(writers)
    results = [None] * writers

    def go(i):
        with client(HOST, "host") as c:
            body = {"property_id": pid, "expected_version": expected,
                    "changes": [{"action": "block", "start_date": d(slot + i), "end_date": d(slot + i + 1),
                                 "note": f"trial {trial} writer {i}"}]}
            barrier.wait()
            t = time.perf_counter()
            r = c.post("/api/v1/properties/availability/update", json=body)
            results[i] = (r.status_code, r.json(), (time.perf_counter() - t) * 1000)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(writers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    codes = Counter(r[0] for r in results)
    losers = [r[1]["error"] for r in results if r[0] == 409]
    with client(HOST, "host") as h:
        after = version(h, pid)
    return {"writers": writers, "trial": trial, "expected_version": expected, "final_version": after,
            "ok_200": codes.get(200, 0), "conflict_409": codes.get(409, 0), "other": sum(v for k, v in codes.items() if k not in (200, 409)),
            "loser_codes": sorted({e["code"] for e in losers}),
            "loser_current_versions": sorted({e["fields"]["current_version"] for e in losers}),
            "blocks_added": block_count(pid) - before_blocks,
            "winner_ms": round(next(r[2] for r in results if r[0] == 200), 1) if codes.get(200) else None,
            "loser_ms_max": round(max((r[2] for r in results if r[0] == 409), default=0), 1)}


def retry_policy(pid: int, writers: int, slot: int) -> list[dict]:
    log, lock = [], threading.Lock()
    barrier = threading.Barrier(writers)

    def go(i):
        with client(HOST, "host") as c:
            barrier.wait()
            for attempt in range(1, 6):
                exp = version(c, pid)
                r = c.post("/api/v1/properties/availability/update", json={
                    "property_id": pid, "expected_version": exp,
                    "changes": [{"action": "block", "start_date": d(slot + i), "end_date": d(slot + i + 1)}]})
                with lock:
                    log.append({"writer": i, "attempt": attempt, "expected_version": exp, "status": r.status_code,
                                "new_version": r.json()["data"]["availability_version"] if r.status_code == 200 else None,
                                "t": time.perf_counter()})
                if r.status_code == 200:
                    return
                time.sleep(0.01 * attempt)          # small backoff before re-reading

    threads = [threading.Thread(target=go, args=(i,)) for i in range(writers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    t0 = min(x["t"] for x in log)
    for x in log:
        x["t_ms"] = round((x.pop("t") - t0) * 1000, 1)
    return sorted(log, key=lambda x: x["t_ms"])


def stale_read_vs_booking(pid: int) -> list[dict]:
    steps = []
    with client(HOST, "host") as h:
        v = version(h, pid)
        steps.append({"step": "host reads calendar", "availability_version": v})
        out = subprocess.run([sys.executable, str(HERE / "publish_event.py"), "booking.pending", "--property-id", str(pid),
                              "--guest-id", "1003", "--check-in", d(100), "--check-out", d(103)],
                             cwd=REPO, env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, check=True)
        rid = json.loads(out.stdout.split("\n", 1)[1])["payload"]["reservation_id"]
        steps.append({"step": f"booking.pending published (reservation {rid[:8]}, {d(100)}..{d(103)})"})
        for _ in range(50):
            if version(h, pid) > v:
                break
            time.sleep(0.1)
        steps.append({"step": "worker applied it: held block mirrored", "availability_version": version(h, pid)})
        r = h.post("/api/v1/properties/availability/update", json={
            "property_id": pid, "expected_version": v,
            "changes": [{"action": "block", "start_date": d(110), "end_date": d(111)}]})
        steps.append({"step": "host writes with the stale version", "status": r.status_code,
                      "code": r.json()["error"]["code"], "fields": r.json()["error"]["fields"]})
        v2 = r.json()["error"]["fields"]["current_version"]
        r = h.post("/api/v1/properties/availability/update", json={
            "property_id": pid, "expected_version": v2,
            "changes": [{"action": "block", "start_date": d(101), "end_date": d(105)}]})
        steps.append({"step": "host re-reads, tries to block over the held nights", "status": r.status_code,
                      "code": r.json()["error"]["code"]})
        r = h.post("/api/v1/properties/availability/update", json={
            "property_id": pid, "expected_version": v2,
            "changes": [{"action": "block", "start_date": d(110), "end_date": d(111)}]})
        steps.append({"step": "host retries a non-overlapping block", "status": r.status_code,
                      "availability_version": r.json()["data"]["availability_version"]})
        subprocess.run([sys.executable, str(HERE / "publish_event.py"), "booking.cancelled", "--property-id", str(pid),
                        "--guest-id", "1003", "--reservation-id", rid], cwd=REPO, env={"PYTHONPATH": str(REPO)},
                       capture_output=True, check=True)
    return steps


def chart(rows, retry, path):
    pyplot = plt()
    fig, axes = pyplot.subplots(1, 2, figsize=(11, 4))
    ws = sorted({r["writers"] for r in rows})
    ok = [sum(r["ok_200"] for r in rows if r["writers"] == w) for w in ws]
    cf = [sum(r["conflict_409"] for r in rows if r["writers"] == w) for w in ws]
    axes[0].bar([str(w) for w in ws], ok, color="#55A868", label="200 (winner)")
    axes[0].bar([str(w) for w in ws], cf, bottom=ok, color="#C44E52", label="409 AVAILABILITY_VERSION_CONFLICT")
    axes[0].set_xlabel("simultaneous writers per trial")
    axes[0].set_ylabel("responses (all trials)")
    axes[0].set_title("Exactly one winner per trial")
    axes[0].legend(fontsize=8)
    for i in sorted({x["writer"] for x in retry}):
        pts = [x for x in retry if x["writer"] == i]
        axes[1].plot([p["t_ms"] for p in pts], [i] * len(pts), color="#999", lw=1)
        for p in pts:
            axes[1].scatter(p["t_ms"], i, color="#55A868" if p["status"] == 200 else "#C44E52", zorder=3)
            if p["status"] == 200:
                axes[1].annotate(f"v{p['new_version']}", (p["t_ms"], i), textcoords="offset points", xytext=(4, 4), fontsize=7)
    axes[1].set_xlabel("ms since start")
    axes[1].set_ylabel("writer")
    axes[1].set_title("Retry after 409: every change lands once, in commit order")
    fig.tight_layout()
    fig.savefig(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--writers", type=int, nargs="+", default=[2, 5, 10])
    args = ap.parse_args()
    require_rate_limit_room(2 * args.trials * sum(args.writers) + 60)
    ctx = header("Concurrent availability updates (spec 13.3)")
    with client(HOST, "host") as h:
        pid = create_listing(h)
    print(f"listing {pid} created for the experiment")
    try:
        rows, slot = [], 0
        for w in args.writers:
            for t in range(1, args.trials + 1):
                rows.append(race(pid, w, t, slot))
                slot += w
        write_csv("availability_conflict_trials", rows)
        summary = []
        for w in args.writers:
            rs = [r for r in rows if r["writers"] == w]
            summary.append({"writers": w, "trials": len(rs),
                            "trials_with_exactly_one_200": sum(r["ok_200"] == 1 for r in rs),
                            "total_200": sum(r["ok_200"] for r in rs), "total_409": sum(r["conflict_409"] for r in rs),
                            "other_status": sum(r["other"] for r in rs),
                            "version_+1_every_trial": all(r["final_version"] == r["expected_version"] + 1 for r in rs),
                            "one_block_per_trial": all(r["blocks_added"] == 1 for r in rs),
                            "loser_current_version_correct": all(r["loser_current_versions"] in ([], [r["final_version"]]) for r in rs)})
        print("\nA) Race: W writers, same expected_version, released together")
        print_table(summary, list(summary[0]))
        print("\n   first trials (version numbers):")
        print_table(rows[:3] + [r for r in rows if r["writers"] == args.writers[-1]][:2],
                    ["writers", "trial", "expected_version", "final_version", "ok_200", "conflict_409", "loser_codes",
                     "loser_current_versions", "blocks_added", "winner_ms", "loser_ms_max"])

        retry = retry_policy(pid, 5, slot + 5)
        write_csv("availability_conflict_retry", retry)
        applied = [x for x in retry if x["status"] == 200]
        print(f"\nB) Retry policy (5 writers, re-read + retry on 409): {len(retry)} attempts, {len(applied)} applied, "
              f"versions {sorted(x['new_version'] for x in applied)}")
        print_table(retry, ["t_ms", "writer", "attempt", "expected_version", "status", "new_version"])

        stale = stale_read_vs_booking(pid)
        write_csv("availability_conflict_stale_read", stale)
        print("\nC) Stale read vs a booking event (Kafka -> property-availability-sync)")
        for s in stale:
            print("  ", json.dumps(s))
        from common import RESULTS
        chart(rows, retry, RESULTS / "availability_conflict.png")
        save_context("availability_conflict", ctx, {"listing": pid, "summary": summary, "retry": retry, "stale_read": stale})
    finally:
        with mysql() as c:
            c.cursor().execute("DELETE FROM properties WHERE property_id=%s", (pid,))
        print(f"\nlisting {pid} removed; properties AUTO_INCREMENT reset to {reset_property_auto_increment()}")


if __name__ == "__main__":
    main()
