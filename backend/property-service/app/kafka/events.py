"""Builders for the events this service produces (API doc 7.6). Key = property_id for all of them.

idempotency_key follows "<event_type>:<entity_id>[:<version>]" (API doc 3.1). Events that can
legitimately repeat for one listing carry a discriminator in the version slot: the listing
version, the availability_version, or the save/unsave time for a guest.
"""
from datetime import date, datetime
from typing import Optional

from shared.kafka import EventEnvelope, new_event
from shared.kafka.topics import (
    AVAILABILITY_UPDATED, PROPERTY_CREATED, PROPERTY_DELETED, PROPERTY_SAVED, PROPERTY_UNSAVED, PROPERTY_UPDATED,
    PROPERTY_VIEWED,
)

SOURCE_SERVICE = "property-service"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _event(topic: str, property_id: int, actor_id: str, payload: dict, trace_id: Optional[str],
           idempotency_key: str, entity_type: str = "property") -> EventEnvelope:
    return new_event(topic, source_service=SOURCE_SERVICE, actor_id=actor_id, entity_type=entity_type,
                     entity_id=str(property_id), payload=payload, trace_id=trace_id, idempotency_key=idempotency_key)


def property_viewed(*, property_id: int, guest_id: int, trace_id: str, request_id: str,
                    check_in: Optional[date], check_out: Optional[date], source: str = "detail") -> EventEnvelope:
    payload = {"property_id": property_id, "guest_id": guest_id, "source": source}
    if check_in is not None and check_out is not None:
        payload["check_in"] = check_in.isoformat()
        payload["check_out"] = check_out.isoformat()
    # Every view is a separate fact: the request_id keeps retries of one request de-duplicated.
    return _event(PROPERTY_VIEWED, property_id, f"guest:{guest_id}", payload, trace_id,
                  f"{PROPERTY_VIEWED}:{property_id}:{request_id}")


def property_created(*, property_id: int, host_id: int, city: str, property_type: str, nightly_price: str,
                     capacity: int, status: str, trace_id: Optional[str]) -> EventEnvelope:
    payload = {"property_id": property_id, "host_id": host_id, "city": city, "property_type": property_type,
               "nightly_price": nightly_price, "capacity": capacity, "status": status}
    return _event(PROPERTY_CREATED, property_id, f"host:{host_id}", payload, trace_id,
                  f"{PROPERTY_CREATED}:{property_id}")


def property_updated(*, property_id: int, host_id: int, version: int, changed_fields: list[str], new_values: dict,
                     trace_id: Optional[str]) -> EventEnvelope:
    """new_values may hold nightly_price, status and amenities (only when they changed)."""
    payload = {"property_id": property_id, "host_id": host_id, "version": version,
               "changed_fields": changed_fields, **new_values}
    return _event(PROPERTY_UPDATED, property_id, f"host:{host_id}", payload, trace_id,
                  f"{PROPERTY_UPDATED}:{property_id}:{version}")


def property_deleted(*, property_id: int, host_id: int, deleted: datetime, trace_id: Optional[str]) -> EventEnvelope:
    payload = {"property_id": property_id, "host_id": host_id, "deleted_datetime": _iso(deleted)}
    return _event(PROPERTY_DELETED, property_id, f"host:{host_id}", payload, trace_id,
                  f"{PROPERTY_DELETED}:{property_id}")


def property_saved(*, property_id: int, guest_id: int, at: datetime, saved: bool,
                   trace_id: Optional[str]) -> EventEnvelope:
    topic = PROPERTY_SAVED if saved else PROPERTY_UNSAVED
    stamp = at.strftime("%Y%m%dT%H%M%S%f")
    return _event(topic, property_id, f"guest:{guest_id}", {"property_id": property_id, "guest_id": guest_id},
                  trace_id, f"{topic}:{property_id}:guest-{guest_id}-{stamp}")


def availability_updated(*, property_id: int, availability_version: int, cause: str, ranges: list[dict],
                         actor_id: str, trace_id: Optional[str], reservation_id: Optional[str] = None) -> EventEnvelope:
    """cause: host_update | booking_pending | booking_approved | booking_released."""
    payload = {"property_id": property_id, "availability_version": availability_version, "cause": cause}
    if reservation_id is not None:
        payload["reservation_id"] = reservation_id
    payload["unavailable_ranges"] = ranges
    return _event(AVAILABILITY_UPDATED, property_id, actor_id, payload, trace_id,
                  f"{AVAILABILITY_UPDATED}:{property_id}:{availability_version}", entity_type="availability")
