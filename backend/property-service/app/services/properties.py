"""Business rules for /properties/get (API doc 7.1).

The shared part of a detail response (everything that does not depend on the caller)
is cached in Redis as property:{id} for 600 s. Per-caller parts are added on every
request: address privacy, is_saved, available_for_dates and price_estimate.
"""
import logging
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from app.cache.redis_cache import BYPASS, HIT, MISS, CacheUnavailable, PropertyCache, detail_key, safe
from app.config import settings
from app.models import Property
from app.repositories import properties as repo
from app.services.errors import invalid_date_range, property_not_found
from app.services.formatting import money, money_or_none, utc_z
from app.services.hosts import HostDirectory
from shared.auth import CurrentUser

logger = logging.getLogger("property_service.properties")

HIDDEN_STATUSES = ("draft", "inactive")
MAX_NIGHTS = 30  # API doc section 4


def validate_stay(check_in: Optional[date], check_out: Optional[date]) -> None:
    """API doc section 4: both or neither, check_in today or later, check_out after check_in,
    at most 30 nights. Otherwise 422 INVALID_DATE_RANGE naming the offending field."""
    if (check_in is None) != (check_out is None):
        missing = "check_out" if check_out is None else "check_in"
        raise invalid_date_range({missing: "check_in and check_out must be sent together."})
    if check_in is None:
        return
    if check_in < date.today():
        raise invalid_date_range({"check_in": "check_in must be today or later."})
    if check_out <= check_in:
        raise invalid_date_range()
    if (check_out - check_in).days > MAX_NIGHTS:
        raise invalid_date_range({"check_out": f"A stay can be at most {MAX_NIGHTS} nights."})


def is_owner(user: CurrentUser, host_id: int) -> bool:
    return user.role == "host" and str(user.user_id) == str(host_id)


def shared_detail(p: Property) -> dict:
    """Caller-independent detail, safe to cache (full address kept here, trimmed per caller)."""
    return {
        "property_id": p.property_id,
        "host_id": p.host_id,
        "title": p.title,
        "description": p.description,
        "property_type": p.property_type,
        "address": {"line1": p.address_line1, "city": p.city, "state": p.state,
                    "postal_code": p.postal_code, "country": p.country},
        "location": {"lat": float(p.latitude), "lng": float(p.longitude)},
        "capacity": p.capacity,
        "bedrooms": p.bedrooms,
        "bathrooms": float(p.bathrooms),
        "amenities": sorted(a.amenity for a in p.amenities),
        "nightly_price": money(p.nightly_price),
        "cleaning_fee": money(p.cleaning_fee),
        "currency": p.currency,
        "status": p.status,
        "rating": money_or_none(p.rating),
        "review_count": p.review_count,
        "version": p.version,
        "created_datetime": utc_z(p.created_datetime),
        "photos": [{"position": ph.position, "url": ph.url} for ph in sorted(p.photos, key=lambda x: x.position)],
        "host": None,  # filled from user-service; cached only when the lookup succeeded
    }


def load_shared_detail(db: Session, cache: PropertyCache, hosts: HostDirectory, property_id: int,
                       trace_id: Optional[str] = None) -> tuple[dict, str]:
    """(shared detail, X-Cache value). Raises 404 when the listing does not exist or is deleted."""
    key = detail_key(property_id)
    try:
        shared, counter = cache.get_json_and_counter(key, property_id)   # counter noted before MySQL is read
        cache_status = HIT if shared is not None else MISS
    except CacheUnavailable:
        shared, counter, cache_status = None, None, BYPASS

    dirty = False
    if shared is None:
        p = repo.get_property(db, property_id)
        if p is None or p.status == "deleted":
            raise property_not_found()
        shared, dirty = shared_detail(p), True
    elif shared["status"] == "deleted":
        raise property_not_found()

    if shared.get("host") is None:
        found = hosts.lookup(shared["host_id"], trace_id=trace_id)
        if found is not None:
            shared["host"], dirty = found, True

    if dirty and cache_status != BYPASS:
        safe(cache.set_json_if_unchanged, key, shared, settings.detail_cache_ttl_s, property_id, counter)
    return shared, cache_status


def price_estimate(nightly_price: str, cleaning_fee: str, check_in: date, check_out: date) -> dict:
    nights = (check_out - check_in).days
    subtotal = Decimal(nightly_price) * nights
    fee = Decimal(cleaning_fee)
    return {"nights": nights, "subtotal": money(subtotal), "cleaning_fee": money(fee),
            "total_before_fees": money(subtotal + fee)}


def get_detail(db: Session, cache: PropertyCache, hosts: HostDirectory, user: CurrentUser, property_id: int,
               check_in: Optional[date], check_out: Optional[date], trace_id: Optional[str] = None) -> tuple[dict, str]:
    validate_stay(check_in, check_out)
    shared, cache_status = load_shared_detail(db, cache, hosts, property_id, trace_id)
    host_id = shared["host_id"]
    owner = is_owner(user, host_id)
    if shared["status"] in HIDDEN_STATUSES and not owner:
        raise property_not_found()

    guest_id = int(user.user_id) if user.role == "guest" else None
    full_address = owner or (guest_id is not None and repo.guest_has_booked_block(db, property_id, guest_id))
    addr = shared["address"]
    address = dict(addr) if full_address else {"city": addr["city"], "state": addr["state"], "country": addr["country"]}

    out = {k: v for k, v in shared.items() if k not in ("host_id", "address", "host", "photos")}
    out["address"] = address
    out["host"] = shared["host"] or {"host_id": host_id, "name": None, "verification_status": None}
    out["is_saved"] = guest_id is not None and repo.is_saved(db, guest_id, property_id)
    if check_in is not None and check_out is not None:
        out["available_for_dates"] = not repo.has_overlapping_block(db, property_id, check_in, check_out)
        out["price_estimate"] = price_estimate(shared["nightly_price"], shared["cleaning_fee"], check_in, check_out)
    out["photos"] = shared["photos"]
    return _ordered(out), cache_status


_ORDER = ["property_id", "title", "description", "property_type", "address", "location", "capacity", "bedrooms",
          "bathrooms", "amenities", "nightly_price", "cleaning_fee", "currency", "status", "rating", "review_count",
          "version", "created_datetime", "host", "is_saved", "available_for_dates", "price_estimate", "photos"]


def _ordered(d: dict) -> dict:
    """Field order as in the API doc example."""
    return {k: d[k] for k in _ORDER if k in d}
