"""Handlers for the property-availability-sync and property-rating-sync consumer groups (API doc 7.5).

Each event is applied in ONE MySQL transaction that also records (consumer_group, idempotency_key)
in property_processed_events, so a redelivered or duplicated event changes nothing (API doc 3.3).
availability.updated is published inside that transaction (key property_id); if Kafka refuses it the
transaction rolls back and the shared consumer retries (1 s, 2 s, 4 s) before dead-lettering.
Redis is invalidated after the commit.
"""
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.cache.invalidation import invalidate_availability, invalidate_listing
from app.cache.redis_cache import PropertyCache
from app.kafka import events
from app.kafka.producer import Publisher
from app.repositories import availability as avail_repo
from app.repositories import consumers as repo
from shared.kafka.consumer import PermanentError, TransientError
from shared.kafka.envelope import EventEnvelope
from shared.kafka.idempotency import mysql_already_processed, mysql_mark_processed
from shared.kafka.topics import (
    AVAILABILITY_UPDATED, BOOKING_APPROVED, BOOKING_CANCELLED, BOOKING_DECLINED, BOOKING_PENDING, REVIEW_CREATED,
)

logger = logging.getLogger("property_service.workers")

PROCESSED_TABLE = "property_processed_events"
AVAILABILITY_GROUP = "property-availability-sync"
RATING_GROUP = "property-rating-sync"
AVAILABILITY_TOPICS = [BOOKING_PENDING, BOOKING_APPROVED, BOOKING_DECLINED, BOOKING_CANCELLED]
RATING_TOPICS = [REVIEW_CREATED]
ACTOR = "service:property-service"
CAUSE = {BOOKING_PENDING: "booking_pending", BOOKING_APPROVED: "booking_approved",
         BOOKING_DECLINED: "booking_released", BOOKING_CANCELLED: "booking_released"}


@dataclass
class Outcome:
    """What to do after the commit."""
    property_id: Optional[int] = None
    availability_changed: bool = False
    listing_changed: bool = False
    notes: list[str] = field(default_factory=list)


# ---------- payload helpers ----------

def _require(p: dict, *names: str) -> None:
    missing = [n for n in names if p.get(n) is None]
    if missing:
        raise PermanentError(f"payload missing {', '.join(missing)}")


def _int(value, prefix: Optional[str] = None) -> int:
    """Accept 1001, "1001" or "guest:1001". Floats and booleans are wrong types (int(12.9) would be 12)."""
    if isinstance(value, str) and ":" in value:
        role, _, value = value.partition(":")
        if prefix and role != prefix:
            raise PermanentError(f"expected a {prefix} id, got {role}")
    if isinstance(value, (bool, float)):
        raise PermanentError(f"invalid id: {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise PermanentError(f"invalid id: {value!r}") from None


def _date(value, name: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise PermanentError(f"invalid {name}: {value!r}") from None


def _stay(p: dict) -> tuple[date, date]:
    start, end = _date(p["check_in"], "check_in"), _date(p["check_out"], "check_out")
    if end <= start:
        raise PermanentError("check_out must be after check_in")
    return start, end


# ---------- run exactly once ----------

def run_once(factory: sessionmaker, group: str, event: EventEnvelope,
             apply: Callable[[Session, EventEnvelope], Outcome]) -> Optional[Outcome]:
    """Apply an event exactly once. Returns None for a duplicate."""
    try:
        with factory() as db, db.begin():
            conn = db.connection()
            if mysql_already_processed(conn, PROCESSED_TABLE, group, event.idempotency_key):
                logger.info("duplicate_event_skipped group=%s key=%s", group, event.idempotency_key)
                return None
            outcome = apply(db, event)
            mysql_mark_processed(conn, PROCESSED_TABLE, group, event.idempotency_key)
        return outcome
    except IntegrityError as exc:
        msg = str(exc.orig)
        if "property_processed_events" in msg:      # another instance recorded the same event first
            logger.info("duplicate_event_race group=%s key=%s", group, event.idempotency_key)
            return None
        if "property_reservation_states" in msg:    # another instance created the state row first: retry
            raise TransientError(f"reservation state race: {msg}") from exc
        raise PermanentError(f"integrity error: {msg}") from exc
    except OperationalError as exc:          # DB down, lock wait timeout, deadlock -> retry 1 s, 2 s, 4 s
        raise TransientError(str(exc)) from exc
    except DBAPIError as exc:
        raise PermanentError(str(exc)) from exc


# ---------- property-availability-sync ----------

# Out-of-order protection: a reservation only moves forward. Kafka keeps one property's events in order,
# but booking-api and booking-worker publish independently, so e.g. booking.cancelled can be processed
# before booking.pending. Each event targets a state; it is applied only if that state ranks higher than
# the reservation's stored state (property_reservation_states), otherwise it is skipped.
TARGET_STATE = {BOOKING_PENDING: "held", BOOKING_APPROVED: "booked",
                BOOKING_DECLINED: "released", BOOKING_CANCELLED: "released"}
RANK = {"held": 1, "booked": 2, "released": 3}


def make_availability_apply(pub: Publisher) -> Callable[[Session, EventEnvelope], Outcome]:
    def apply(db: Session, event: EventEnvelope) -> Outcome:
        p = event.payload
        topic = event.event_type
        if topic not in TARGET_STATE:
            raise PermanentError(f"unexpected event_type {topic}")
        _require(p, "reservation_id", "property_id")
        property_id = _int(p["property_id"])
        reservation_id = str(p["reservation_id"])
        if len(reservation_id) > 36:
            raise PermanentError("reservation_id longer than 36 characters")
        target = TARGET_STATE[topic]
        if target != "released":                      # validate before touching any row
            _require(p, "guest_id", "check_in", "check_out")
            start, end = _stay(p)
            guest_id = _int(p["guest_id"], "guest")
        listing = repo.lock_listing(db, property_id)  # serializes with host updates of this listing
        if listing is None:
            return Outcome(notes=[f"unknown property {property_id}: skipped"])
        if listing.status == "deleted" and target != "released":
            logger.info("event_for_deleted_listing_skipped property_id=%s reservation_id=%s event=%s",
                        property_id, reservation_id, topic)
            return Outcome(notes=[f"property {property_id} is deleted: {topic} skipped"])
        stored = repo.lock_reservation_state(db, reservation_id)
        if stored is not None and RANK[stored.state] >= RANK[target]:
            logger.info("event_out_of_order_skipped reservation_id=%s event=%s target=%s stored=%s(last %s)",
                        reservation_id, topic, target, stored.state, stored.last_event)
            return Outcome(notes=[f"skipped: reservation already {stored.state} (last event {stored.last_event})"])

        block = repo.block_by_reservation(db, reservation_id)
        changed = True
        if target == "held":
            if block is None:
                repo.insert_booking_block(db, property_id=property_id, start=start, end=end, status="held",
                                          reservation_id=reservation_id, guest_id=guest_id)
            else:
                changed = False                       # block mirrored before state tracking existed
        elif target == "booked":
            if block is None:                         # approved before pending: create it booked
                repo.insert_booking_block(db, property_id=property_id, start=start, end=end, status="booked",
                                          reservation_id=reservation_id, guest_id=guest_id)
            elif block.status != "booked":
                repo.set_block_status(db, block.availability_id, "booked")
            else:
                changed = False
        else:                                         # released (terminal)
            if block is not None:
                repo.delete_block(db, block.availability_id)
            else:
                changed = False                       # cancelled before pending: nothing to release yet
        repo.save_reservation_state(db, reservation_id=reservation_id, property_id=property_id, state=target,
                                    event=topic, exists=stored is not None)
        if not changed:
            return Outcome(notes=[f"state {target} recorded; calendar unchanged"])

        version = repo.bump_availability_version(db, property_id)
        env = events.availability_updated(
            property_id=property_id, availability_version=version, cause=CAUSE[topic],
            ranges=avail_repo.current_and_future_ranges(db, property_id, date.today()),
            actor_id=ACTOR, trace_id=event.trace_id, reservation_id=reservation_id)
        try:
            pub.publish(AVAILABILITY_UPDATED, env, str(property_id))
        except Exception as exc:  # noqa: BLE001 - roll back and let the consumer retry
            raise TransientError(f"availability.updated not published: {exc}") from exc
        return Outcome(property_id=property_id, availability_changed=True)
    return apply


# ---------- property-rating-sync ----------

def apply_rating(db: Session, event: EventEnvelope) -> Outcome:
    p = event.payload
    _require(p, "property_id", "rating")
    property_id = _int(p["property_id"])
    rating = p["rating"]
    if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
        raise PermanentError(f"rating must be an integer 1-5, got {rating!r}")
    listing = repo.lock_listing(db, property_id)
    if listing is None:
        return Outcome(notes=[f"unknown property {property_id}: skipped"])
    new_rating, new_count = repo.apply_review(db, listing, rating)
    logger.info("rating_updated property_id=%s rating=%s review_count=%s", property_id, new_rating, new_count)
    return Outcome(property_id=property_id, listing_changed=True)


# ---------- wiring ----------

def after_commit(cache: PropertyCache, outcome: Optional[Outcome]) -> None:
    if outcome is None or outcome.property_id is None:
        return
    if outcome.availability_changed:
        invalidate_availability(cache, outcome.property_id)
    if outcome.listing_changed:
        invalidate_listing(cache, outcome.property_id)


def _duplicate_outcome(group: str, event: EventEnvelope) -> Optional[Outcome]:
    """Invalidation is idempotent, so a redelivered event invalidates its listing again."""
    try:
        property_id = _int(event.payload.get("property_id"))
    except PermanentError:
        return None
    if group == AVAILABILITY_GROUP:
        return Outcome(property_id=property_id, availability_changed=True)
    return Outcome(property_id=property_id, listing_changed=True)


def make_handler(factory: sessionmaker, group: str, cache: PropertyCache,
                 pub: Optional[Publisher] = None) -> Callable[[EventEnvelope], None]:
    apply = make_availability_apply(pub) if group == AVAILABILITY_GROUP else apply_rating

    def handle(event: EventEnvelope) -> None:
        outcome = run_once(factory, group, event, apply)
        if outcome is None:          # duplicate: the first delivery may have crashed before invalidating Redis
            outcome = _duplicate_outcome(group, event)
        after_commit(cache, outcome)
        if outcome is not None and outcome.notes:
            logger.info("event_noop group=%s key=%s notes=%s", group, event.idempotency_key, outcome.notes)
    return handle
