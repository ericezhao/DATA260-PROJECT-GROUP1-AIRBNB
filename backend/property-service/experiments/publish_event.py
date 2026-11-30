#!/usr/bin/env python3
"""Publish valid (or deliberately malformed) envelopes that property-service consumes.

booking-service and review-service do not publish yet, so this stands in for them with the exact
payloads of API doc 8.4 and 10.2. Run from the repository root:

  PYTHONPATH=. .venv/bin/python backend/property-service/experiments/publish_event.py booking.pending \\
      --property-id 1 --guest-id 1001 --check-in 2026-12-18 --check-out 2026-12-20
  ... booking.approved  --property-id 1 --reservation-id <uuid from the pending call>
  ... booking.cancelled --property-id 1 --reservation-id <uuid>
  ... review.created    --property-id 1 --rating 5
  ... booking.pending   --property-id 1 --malformed      # missing trace_id -> booking.pending.dlq
  ... review.created    --property-id 1 --rating 4 --copies 2   # same envelope twice (duplicate test)

Prints the envelope and the partition/offset it was written to.
"""
import argparse
import json
import sys
import uuid
from datetime import date

from shared.config import InfraSettings
from shared.kafka import new_event

BOOKING = ("booking.pending", "booking.approved", "booking.declined", "booking.cancelled")


def build(args) -> dict:
    rid = args.reservation_id or str(uuid.uuid4())
    if args.topic in BOOKING:
        payload = {"reservation_id": rid, "property_id": args.property_id, "guest_id": args.guest_id,
                   "host_id": args.host_id, "check_in": args.check_in, "check_out": args.check_out}
        if args.topic == "booking.pending":
            nights = (date.fromisoformat(args.check_out) - date.fromisoformat(args.check_in)).days
            payload.update(nights=nights, price_breakdown={"nightly_price": "189.00", "nights": nights})
        if args.topic == "booking.declined":
            payload["reason"] = "Dates no longer work"
        if args.topic == "booking.cancelled":
            payload.update(cancelled_by=f"guest:{args.guest_id}", cancellation_reason="Plans changed",
                           previous_status="approved")
        env = new_event(args.topic, source_service="booking-api" if args.topic != "booking.pending" else "booking-worker",
                        actor_id=f"guest:{args.guest_id}", entity_type="reservation", entity_id=rid,
                        payload=payload, trace_id=args.trace_id)
    else:
        review_id = uuid.uuid4().hex[:24]
        payload = {"review_id": review_id, "reservation_id": rid, "property_id": args.property_id,
                   "guest_id": args.guest_id, "host_id": args.host_id, "rating": args.rating}
        env = new_event(args.topic, source_service="review-service", actor_id=f"guest:{args.guest_id}",
                        entity_type="review", entity_id=review_id, payload=payload, trace_id=args.trace_id)
    data = json.loads(env.model_dump_json())
    if args.malformed:
        data.pop("trace_id")
    return data


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("topic", choices=BOOKING + ("review.created",))
    ap.add_argument("--property-id", type=int, required=True)
    ap.add_argument("--reservation-id")
    ap.add_argument("--guest-id", type=int, default=1001)
    ap.add_argument("--host-id", type=int, default=501)
    ap.add_argument("--check-in", default="2026-12-18")
    ap.add_argument("--check-out", default="2026-12-20")
    ap.add_argument("--rating", type=int, default=5)
    ap.add_argument("--trace-id")
    ap.add_argument("--copies", type=int, default=1, help="publish the identical envelope N times")
    ap.add_argument("--malformed", action="store_true", help="drop trace_id (invalid envelope)")
    args = ap.parse_args()

    from kafka import KafkaProducer
    data = build(args)
    producer = KafkaProducer(bootstrap_servers=InfraSettings().kafka_bootstrap_servers, acks="all")
    for _ in range(args.copies):
        md = producer.send(args.topic, key=str(args.property_id).encode(),
                           value=json.dumps(data).encode()).get(timeout=10)
        print(json.dumps({"topic": md.topic, "partition": md.partition, "offset": md.offset}))
    producer.close()
    print(json.dumps(data, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
