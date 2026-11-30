"""create / update / delete / byHost (API doc 7.1, 7.2).

Write pattern for every route that publishes an event:
  1. validate and change rows inside one transaction (listing row locked FOR UPDATE where needed)
  2. publish the event (key property_id) -> broker down: rollback, 503 BROKER_UNAVAILABLE, nothing stored
  3. commit
  4. invalidate Redis (after the commit, so a reader cannot re-cache the old row)
"""
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from app.cache.invalidation import invalidate_availability, invalidate_listing
from app.cache.redis_cache import PropertyCache
from app.kafka import events
from app.kafka.producer import Publisher, publish_or_fail
from app.models import Property, PropertyAmenity
from app.repositories import listings as repo
from app.schemas.listings import NOT_EDITABLE, ByHostIn, CreatePropertyIn, UpdatePropertyIn
from app.services.errors import property_not_found
from app.services.formatting import money, money_or_none, utc_z
from shared.auth import CurrentUser
from shared.errors import AppError
from shared.kafka.topics import PROPERTY_CREATED, PROPERTY_DELETED, PROPERTY_UPDATED
from shared.schemas import make_page


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def not_owner() -> AppError:
    return AppError(403, "NOT_PROPERTY_OWNER", "You can only change your own listings.")


def owned_or_raise(p: Property | None, user: CurrentUser) -> Property:
    if p is None or p.status == "deleted":
        raise property_not_found()
    if str(p.host_id) != str(user.user_id):
        raise not_owner()
    return p


# ---------- create ----------

def create(db: Session, cache: PropertyCache, pub: Publisher, user: CurrentUser, body: CreatePropertyIn,
           trace_id: str) -> dict:
    host_id, now = int(user.user_id), utcnow()
    p = Property(
        host_id=host_id, title=body.title, description=body.description, property_type=body.property_type,
        address_line1=body.address.line1, city=body.address.city, state=body.address.state,
        postal_code=body.address.postal_code, country=body.address.country,
        latitude=Decimal(str(body.location.lat)).quantize(Decimal("0.000001")),
        longitude=Decimal(str(body.location.lng)).quantize(Decimal("0.000001")),
        capacity=body.capacity, bedrooms=body.bedrooms, bathrooms=body.bathrooms,
        nightly_price=body.nightly_price, cleaning_fee=body.cleaning_fee, currency=body.currency,
        status=body.status, rating=None, review_count=0, version=1, availability_version=1,
        created_datetime=now, updated_datetime=now)
    p.amenities = [PropertyAmenity(amenity=a) for a in sorted(set(body.amenities))]
    try:
        db.add(p)
        db.flush()
        repo.replace_photos(db, p.property_id, body.photos)
        publish_or_fail(pub, PROPERTY_CREATED, events.property_created(
            property_id=p.property_id, host_id=host_id, city=p.city, property_type=p.property_type,
            nightly_price=money(p.nightly_price), capacity=p.capacity, status=p.status, trace_id=trace_id),
            str(p.property_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_listing(cache, p.property_id)          # search epoch++ (a new active listing changes results)
    return {"property_id": p.property_id, "host_id": host_id, "status": p.status, "version": 1,
            "created_datetime": utc_z(now)}


# ---------- update ----------

SIMPLE_FIELDS = ("title", "description", "property_type", "capacity", "bedrooms", "bathrooms", "nightly_price",
                 "cleaning_fee", "currency", "status")


def _changes(p: Property, body: UpdatePropertyIn, amenities_now: list[str], photos_now: list[str]) -> tuple[dict, list]:
    """(column values to write, changed field names). Only fields whose value really changes count."""
    sent = body.model_fields_set
    values, changed = {}, []
    for f in SIMPLE_FIELDS:
        if f in sent and getattr(body, f) is not None:
            new = getattr(body, f)
            old = getattr(p, f)
            differs = Decimal(str(new)) != Decimal(str(old)) if isinstance(old, Decimal) else new != old
            if differs:
                values[f] = new
                changed.append(f)
    if "address" in sent and body.address is not None:
        a = body.address
        new = {"address_line1": a.line1, "city": a.city, "state": a.state, "postal_code": a.postal_code,
               "country": a.country}
        if any(getattr(p, k) != v for k, v in new.items()):
            values.update(new)
            changed.append("address")
    if "location" in sent and body.location is not None:
        lat = Decimal(str(body.location.lat)).quantize(Decimal("0.000001"))
        lng = Decimal(str(body.location.lng)).quantize(Decimal("0.000001"))
        if (lat, lng) != (p.latitude, p.longitude):
            values.update(latitude=lat, longitude=lng)
            changed.append("location")
    if "amenities" in sent and body.amenities is not None and sorted(set(body.amenities)) != amenities_now:
        changed.append("amenities")
    if "photos" in sent and body.photos is not None and list(body.photos) != photos_now:
        changed.append("photos")
    return values, changed


def update_listing(db: Session, cache: PropertyCache, pub: Publisher, user: CurrentUser, body: UpdatePropertyIn,
                   trace_id: str) -> dict:
    bad = [f for f in NOT_EDITABLE if f in body.model_fields_set]
    if bad:
        raise AppError(422, "FIELD_NOT_EDITABLE", "One or more fields cannot be changed.",
                       fields={f: "This field is not editable." for f in bad})
    for f in body.model_fields_set - {"property_id", "version"} - set(NOT_EDITABLE):
        if getattr(body, f) is None:
            raise AppError(422, "VALIDATION_ERROR", "One or more fields are invalid.",
                           fields={f: "Field may not be null; omit it to keep the current value."})
    try:
        p = owned_or_raise(repo.get_plain(db, body.property_id), user)
        if p.version != body.version:
            raise version_conflict(p.version)
        values, changed = _changes(p, body, repo.current_amenities(db, p.property_id),
                                   repo.current_photo_keys(db, p.property_id))
        if not changed:                                    # nothing to change: no new version, no event
            db.rollback()
            return {"property_id": p.property_id, "version": p.version, "updated_datetime": utc_z(p.updated_datetime)}
        now = utcnow()
        values["updated_datetime"] = now
        if repo.update_if_version(db, p.property_id, body.version, values) == 0:
            db.rollback()                                  # a concurrent writer won
            current = repo.get_plain(db, body.property_id)
            if current is None or current.status == "deleted":
                raise property_not_found()
            raise version_conflict(current.version)
        if "amenities" in changed:
            repo.replace_amenities(db, p.property_id, list(body.amenities))
        if "photos" in changed:
            repo.replace_photos(db, p.property_id, list(body.photos))
        new_version = body.version + 1
        new_values = {}
        if "nightly_price" in changed:
            new_values["nightly_price"] = money(body.nightly_price)
        if "status" in changed:
            new_values["status"] = body.status
        if "amenities" in changed:
            new_values["amenities"] = sorted(set(body.amenities))
        publish_or_fail(pub, PROPERTY_UPDATED, events.property_updated(
            property_id=p.property_id, host_id=p.host_id, version=new_version, changed_fields=changed,
            new_values=new_values, trace_id=trace_id), str(p.property_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_listing(cache, body.property_id)            # after the commit: no stale price is re-cached
    return {"property_id": body.property_id, "version": new_version, "updated_datetime": utc_z(now)}


def version_conflict(current: int) -> AppError:
    return AppError(409, "VERSION_CONFLICT", "The listing was changed by someone else. Reload and try again.",
                    fields={"current_version": current})


# ---------- delete ----------

def delete_listing(db: Session, cache: PropertyCache, pub: Publisher, user: CurrentUser, property_id: int,
                   trace_id: str) -> None:
    try:
        p = owned_or_raise(repo.lock_property(db, property_id), user)
        if repo.has_future_reservation_blocks(db, property_id, date.today()):
            raise AppError(409, "PROPERTY_HAS_UPCOMING_RESERVATIONS",
                           "This listing has upcoming held or booked dates. Cancel those reservations first.")
        now = utcnow()
        repo.soft_delete(db, property_id, now)
        publish_or_fail(pub, PROPERTY_DELETED, events.property_deleted(
            property_id=property_id, host_id=p.host_id, deleted=now, trace_id=trace_id), str(property_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_listing(cache, property_id)
    invalidate_availability(cache, property_id)


# ---------- byHost ----------

def by_host(db: Session, user: CurrentUser, body: ByHostIn) -> dict:
    total, rows = repo.by_host(db, int(user.user_id), q=body.q, statuses=body.status, city=body.city,
                               page=body.page, page_size=body.page_size, today=date.today())
    items = [{"property_id": r.property_id, "title": r.title, "status": r.status,
              "nightly_price": money(r.nightly_price), "rating": money_or_none(r.rating),
              "review_count": r.review_count, "upcoming_booked_nights": int(r.upcoming_booked_nights),
              "version": r.version} for r in rows]
    return make_page(items, body.page, body.page_size, total).model_dump()
