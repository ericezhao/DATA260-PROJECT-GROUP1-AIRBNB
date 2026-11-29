"""Builders for the events this service produces (API doc 7.6). Key = property_id for all of them."""
from datetime import date
from typing import Optional

from shared.kafka import EventEnvelope, new_event
from shared.kafka.topics import PROPERTY_VIEWED

SOURCE_SERVICE = "property-service"


def property_viewed(*, property_id: int, guest_id: int, trace_id: str, request_id: str,
                    check_in: Optional[date], check_out: Optional[date], source: str = "detail") -> EventEnvelope:
    payload = {"property_id": property_id, "guest_id": guest_id, "source": source}
    if check_in is not None and check_out is not None:
        payload["check_in"] = check_in.isoformat()
        payload["check_out"] = check_out.isoformat()
    # Every view is a separate fact: the request_id keeps retries of one request de-duplicated.
    return new_event(PROPERTY_VIEWED, source_service=SOURCE_SERVICE, actor_id=f"guest:{guest_id}",
                     entity_type="property", entity_id=str(property_id), payload=payload,
                     trace_id=trace_id, idempotency_key=f"{PROPERTY_VIEWED}:{property_id}:{request_id}")
