"""Availability read and host update (API doc 7.4; spec 13.3).

Conflict policy
  * Detection: the host sends expected_version (the availability_version it read). The write runs
    UPDATE properties SET availability_version = availability_version + 1
     WHERE property_id = :id AND availability_version = :expected
    in the same transaction as the block changes. The row lock makes a concurrent writer wait; after the
    winner commits, the loser's UPDATE matches 0 rows -> 409 AVAILABILITY_VERSION_CONFLICT with
    current_version. The loser must re-read and retry (first writer wins; nothing is merged silently).
  * Booking-sourced blocks always win: a host block may not overlap held/booked dates and a booking block
    cannot be unblocked by the host (409 OVERLAPS_RESERVATION). Held dates are also checked in
    reservation_nights, because a hold lands there before the consumer mirrors it into availability_blocks.
  * All changes apply atomically; any error rolls back the version increment too.
"""
from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from app.cache.invalidation import invalidate_availability
from app.cache.redis_cache import BYPASS, HIT, MISS, CacheUnavailable, PropertyCache, availability_key, safe
from app.config import settings
from app.kafka import events
from app.kafka.producer import Publisher, publish_or_fail
from app.repositories import availability as repo
from app.repositories import listings as listing_repo
from app.schemas.availability import AvailabilityUpdateIn, BlockChange
from app.services.errors import invalid_date_range, property_not_found
from app.services.formatting import utc_z
from app.services.properties import HIDDEN_STATUSES, is_owner
from shared.auth import CurrentUser
from shared.errors import AppError
from shared.kafka.topics import AVAILABILITY_UPDATED

MAX_WINDOW_DAYS = 365


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------- read ----------

def _window_check(start: date, end: date) -> None:
    if end <= start:
        raise invalid_date_range({"end_date": "end_date must be after start_date."})
    if (end - start).days > MAX_WINDOW_DAYS:
        raise invalid_date_range({"end_date": f"The window can be at most {MAX_WINDOW_DAYS} days."})


def _load_window(db: Session, property_id: int, start: date, end: date) -> dict | None:
    p = listing_repo.get_plain(db, property_id)
    if p is None or p.status == "deleted":
        return None
    return {
        "host_id": p.host_id, "status": p.status, "availability_version": p.availability_version,
        "ranges": [{"availability_id": b.availability_id, "start_date": b.start_date.isoformat(),
                    "end_date": b.end_date.isoformat(), "status": b.status, "source": b.source,
                    "updated_datetime": utc_z(b.updated_datetime)}
                   for b in repo.blocks_in_window(db, property_id, start, end)],
    }


def read(db: Session, cache: PropertyCache, user: CurrentUser, property_id: int, start: date,
         end: date) -> tuple[dict, str]:
    _window_check(start, end)
    key = availability_key(property_id, f"{start.isoformat()}_{end.isoformat()}")
    try:
        cached, counter = cache.get_json_and_counter(key, property_id)    # counter noted before MySQL is read
        status = HIT if cached is not None else MISS
    except CacheUnavailable:
        cached, counter, status = None, None, BYPASS
    if cached is None:
        cached = _load_window(db, property_id, start, end)
        if cached is None:
            raise property_not_found()
        if status == MISS:
            safe(cache.set_json_if_unchanged, key, cached, settings.availability_cache_ttl_s, property_id, counter)
    owner = is_owner(user, cached["host_id"])
    if cached["status"] in HIDDEN_STATUSES and not owner:
        raise property_not_found()
    ranges = cached["ranges"] if owner else [
        {"start_date": r["start_date"], "end_date": r["end_date"], "status": "unavailable"} for r in cached["ranges"]]
    return {"property_id": property_id, "start_date": start.isoformat(), "end_date": end.isoformat(),
            "availability_version": cached["availability_version"], "unavailable_ranges": ranges}, status


# ---------- update ----------

def _validate_changes(body: AvailabilityUpdateIn, today: date) -> None:
    for i, ch in enumerate(body.changes):
        if isinstance(ch, BlockChange):
            if ch.start_date < today:
                raise invalid_date_range({f"changes.{i}.start_date": "start_date must be today or later."})
            if ch.end_date <= ch.start_date:
                raise invalid_date_range({f"changes.{i}.end_date": "end_date must be after start_date."})
            if (ch.end_date - ch.start_date).days > MAX_WINDOW_DAYS:
                raise invalid_date_range({f"changes.{i}.end_date": f"A block can be at most {MAX_WINDOW_DAYS} days."})


def overlaps_reservation(fields: dict) -> AppError:
    return AppError(409, "OVERLAPS_RESERVATION",
                    "These dates overlap a guest reservation. Reservation dates can only change through bookings.",
                    fields=fields)


def update(db: Session, cache: PropertyCache, pub: Publisher, user: CurrentUser, body: AvailabilityUpdateIn,
           trace_id: str) -> dict:
    today = date.today()
    _validate_changes(body, today)
    try:
        # READ COMMITTED for the whole transaction: plain reads after the properties row lock see the latest
        # commits, and no gap locks are taken (see repo.first_reservation_night).
        db.connection(execution_options={"isolation_level": "READ COMMITTED"})
        p = listing_repo.get_plain(db, body.property_id)
        if p is None or p.status == "deleted":
            raise property_not_found()
        if str(p.host_id) != str(user.user_id):
            raise AppError(403, "NOT_PROPERTY_OWNER", "You can only change your own listings.")
        if repo.compare_and_increment(db, body.property_id, body.expected_version) == 0:
            db.rollback()
            current = listing_repo.get_plain(db, body.property_id)
            if current is None or current.status == "deleted":
                raise property_not_found()
            raise AppError(409, "AVAILABILITY_VERSION_CONFLICT",
                           "Availability was changed by someone else. Reload the calendar and try again.",
                           fields={"current_version": current.availability_version})
        now = _now()
        for i, ch in enumerate(body.changes):              # unblocks first, then new blocks
            if ch.action != "unblock":
                continue
            block = repo.get_block(db, body.property_id, ch.availability_id)
            if block is None:
                raise AppError(404, "AVAILABILITY_NOT_FOUND", "Availability block not found.",
                               fields={f"changes.{i}.availability_id": "No such block on this listing."})
            if block.source == "booking":
                raise overlaps_reservation({f"changes.{i}.availability_id":
                                            "Booking blocks change only through the reservation."})
            repo.delete_block(db, block.availability_id)
        created = []
        for i, ch in enumerate(body.changes):
            if ch.action != "block":
                continue
            clash = repo.overlapping_reservation(db, body.property_id, ch.start_date, ch.end_date)
            if clash is not None:
                raise overlaps_reservation({f"changes.{i}": f"Overlaps {clash.status} dates "
                                            f"{clash.start_date.isoformat()} to {clash.end_date.isoformat()}."})
            night = repo.first_reservation_night(db, body.property_id, ch.start_date, ch.end_date)
            if night is not None:
                raise overlaps_reservation({f"changes.{i}": f"Overlaps a guest reservation on {night.isoformat()}."})
            new_id = repo.insert_host_block(db, body.property_id, ch.start_date, ch.end_date, ch.note, now)
            created.append({"availability_id": new_id, "start_date": ch.start_date.isoformat(),
                            "end_date": ch.end_date.isoformat(), "status": "blocked", "source": "host",
                            "updated_datetime": utc_z(now)})
        new_version = body.expected_version + 1
        publish_or_fail(pub, AVAILABILITY_UPDATED, events.availability_updated(
            property_id=body.property_id, availability_version=new_version, cause="host_update",
            ranges=repo.current_and_future_ranges(db, body.property_id, today), actor_id=user.actor_id,
            trace_id=trace_id), str(body.property_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_availability(cache, body.property_id)
    return {"property_id": body.property_id, "availability_version": new_version, "updated_datetime": utc_z(now),
            "blocks": created}
