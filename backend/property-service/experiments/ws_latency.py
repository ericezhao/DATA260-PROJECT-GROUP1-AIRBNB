#!/usr/bin/env python3
"""Live availability notification latency over WebSockets (spec 13.4, API doc 7.4).

    PYTHONPATH=. .venv/bin/python backend/property-service/experiments/ws_latency.py \\
        [--events 100] [--viewers 5] [--property-id 1]

Path measured (all real processes): this script publishes booking.pending / booking.cancelled to Kafka
-> property-availability-sync worker (MySQL + Redis invalidation) -> availability.updated -> property-ws-notifier
(inside the API) -> WebSocket push to every viewer of the property.
Two latencies per received message:
  * event -> UI : receive time - event_timestamp of availability.updated (the API doc definition)
  * booking -> UI: receive time - time this script published the booking event (end to end through two hops)
Needs the API (:8111) and the worker (python -m app.workers). The held block is released after each pair,
so the property ends as it started. Writes results/ws_latency*.csv, ws_latency.png, ws_latency_run.json.
"""
import argparse
import asyncio
import json
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import websockets

from common import require_rate_limit_room, API, REPO, header, plt, print_table, save_context, summarize, token, write_csv


def publish(producer, topic, pid, rid, ci, co, guest=1005):
    from shared.kafka import new_event
    payload = {"reservation_id": rid, "property_id": pid, "guest_id": guest, "host_id": 501,
               "check_in": ci, "check_out": co}
    if topic == "booking.cancelled":
        payload.update(cancelled_by=f"guest:{guest}", cancellation_reason="latency test", previous_status="pending_host")
    env = new_event(topic, source_service="booking-api", actor_id=f"guest:{guest}", entity_type="reservation",
                    entity_id=rid, payload=payload)
    sent_at = datetime.now(timezone.utc)
    producer.send(topic, key=str(pid).encode(), value=env.model_dump_json().encode()).get(timeout=10)
    return env.trace_id, sent_at


async def run(args) -> tuple[list[dict], list[dict]]:
    from kafka import KafkaProducer
    from shared.config import InfraSettings
    producer = KafkaProducer(bootstrap_servers=InfraSettings().kafka_bootstrap_servers, acks="all")
    ws_base = API.replace("http", "ws")
    sockets = [await websockets.connect(f"{ws_base}/ws/properties/{args.property_id}/availability?token="
                                        f"{token(1100 + i, 'guest')}") for i in range(args.viewers)]
    received: list[dict] = []
    sent: dict[str, dict] = {}

    async def reader(i, ws):
        try:
            async for raw in ws:
                now = datetime.now(timezone.utc)
                msg = json.loads(raw)
                received.append({"viewer": i, "trace_id": msg["trace_id"], "availability_version": msg["availability_version"],
                                 "received_at": now, "event_timestamp": msg["event_timestamp"]})
        except websockets.ConnectionClosed:
            pass

    tasks = [asyncio.create_task(reader(i, ws)) for i, ws in enumerate(sockets)]
    await asyncio.sleep(1)
    base = date.today() + timedelta(days=200)
    for k in range(args.events):
        rid = str(uuid.uuid4())
        ci = (base + timedelta(days=(k % 50) * 3)).isoformat()
        co = (base + timedelta(days=(k % 50) * 3 + 2)).isoformat()
        topic = "booking.pending"
        trace, at = await asyncio.to_thread(publish, producer, topic, args.property_id, rid, ci, co)
        sent[trace] = {"kind": topic, "sent_at": at}
        await asyncio.sleep(args.gap)
        trace, at = await asyncio.to_thread(publish, producer, "booking.cancelled", args.property_id, rid, ci, co)
        sent[trace] = {"kind": "booking.cancelled", "sent_at": at}
        await asyncio.sleep(args.gap)
    deadline = time.time() + 15
    while time.time() < deadline and len(received) < 2 * args.events * args.viewers:
        await asyncio.sleep(0.2)
    for ws in sockets:
        await ws.close()
    for t in tasks:
        t.cancel()
    producer.close()

    rows = []
    for r in received:
        ev_ts = datetime.fromisoformat(r["event_timestamp"].replace("Z", "+00:00"))
        src = sent.get(r["trace_id"])
        rows.append({"viewer": r["viewer"], "trace_id": r["trace_id"], "availability_version": r["availability_version"],
                     "booking_event": src["kind"] if src else None,
                     "event_to_ui_ms": round((r["received_at"] - ev_ts).total_seconds() * 1000, 2),
                     "booking_to_ui_ms": round((r["received_at"] - src["sent_at"]).total_seconds() * 1000, 2) if src else None})
    sent_rows = [{"trace_id": k, **v, "sent_at": v["sent_at"].isoformat()} for k, v in sent.items()]
    return rows, sent_rows


def chart(rows, path):
    pyplot = plt()
    fig, axes = pyplot.subplots(1, 2, figsize=(11, 4))
    a = [r["event_to_ui_ms"] for r in rows]
    b = [r["booking_to_ui_ms"] for r in rows if r["booking_to_ui_ms"] is not None]
    axes[0].hist(a, bins=40, color="#4C72B0", alpha=0.85)
    axes[0].set_title("availability.updated event -> WebSocket receive")
    axes[0].set_xlabel("ms")
    axes[0].set_ylabel("messages")
    axes[1].hist(b, bins=40, color="#DD8452", alpha=0.85)
    axes[1].set_title("booking event published -> WebSocket receive (2 Kafka hops)")
    axes[1].set_xlabel("ms")
    fig.tight_layout()
    fig.savefig(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=100, help="pending+cancelled pairs")
    ap.add_argument("--viewers", type=int, default=5)
    ap.add_argument("--property-id", type=int, default=1)
    ap.add_argument("--gap", type=float, default=0.15, help="seconds between published events")
    args = ap.parse_args()
    require_rate_limit_room(0)        # WebSocket and Kafka only: the HTTP limit does not apply, but the API must run
    ctx = header("WebSocket availability notification latency (spec 13.4)")
    rows, sent = asyncio.run(run(args))
    write_csv("ws_latency_raw", rows)
    write_csv("ws_latency_sent", sent)
    expected = 2 * args.events * args.viewers
    summary = [{"metric": "event -> UI", **summarize([r["event_to_ui_ms"] for r in rows])},
               {"metric": "booking published -> UI", **summarize([r["booking_to_ui_ms"] for r in rows
                                                                  if r["booking_to_ui_ms"] is not None])}]
    write_csv("ws_latency_summary", summary)
    print(f"\npublished {len(sent)} booking events; viewers {args.viewers}; messages expected {expected}, "
          f"received {len(rows)} ({100 * len(rows) / expected:.1f}%)")
    versions = sorted({r["availability_version"] for r in rows})
    print(f"availability_version range {versions[0]}..{versions[-1]}; every viewer saw versions in increasing order: "
          f"{all([x['availability_version'] for x in rows if x['viewer'] == v] == sorted(x['availability_version'] for x in rows if x['viewer'] == v) for v in range(args.viewers))}")
    print_table(summary, ["metric", "n", "avg_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms"])
    from common import RESULTS
    chart(rows, RESULTS / "ws_latency.png")
    save_context("ws_latency", ctx, {"args": vars(args), "expected_messages": expected, "received": len(rows),
                                     "summary": summary})


if __name__ == "__main__":
    main()
