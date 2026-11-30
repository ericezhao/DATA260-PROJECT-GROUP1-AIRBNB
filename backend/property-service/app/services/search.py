"""POST /properties/search (API doc 7.2 + agreed `q`).

Strategies (spec 13.8 experiment flag):
  indexed  - MySQL with the composite indexes; q uses LIKE
  fulltext - same filters; q uses MATCH(title, description) AGAINST (... IN NATURAL LANGUAGE MODE)
  cached   - indexed + Redis key search:{epoch}:{sha256(normalized filters)}, TTL 300 s (default)
"""
import hashlib
import json
import time
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.cache.redis_cache import BYPASS, HIT, MISS, CacheUnavailable, PropertyCache, safe, search_key
from app.config import settings
from app.repositories import search as repo
from app.schemas.search import SearchIn
from app.services.formatting import money, money_or_none
from shared.errors import AppError
from shared.schemas import make_page

MAX_RANGE_DAYS = 365


def _invalid(fields: dict) -> AppError:
    return AppError(422, "INVALID_FILTER", next(iter(fields.values())), fields=fields)


def validate(body: SearchIn) -> None:
    if (body.check_in is None) != (body.check_out is None):
        missing = "check_out" if body.check_out is None else "check_in"
        raise _invalid({missing: "check_in and check_out must be sent together."})
    if body.check_in is not None:
        if body.check_in < date.today():
            raise _invalid({"check_in": "check_in must be today or later."})
        if body.check_out <= body.check_in:
            raise _invalid({"check_out": "check_out must be after check_in."})
        if (body.check_out - body.check_in).days > MAX_RANGE_DAYS:
            raise AppError(400, "DATE_RANGE_TOO_LONG", f"The date range can be at most {MAX_RANGE_DAYS} days.",
                           fields={"check_out": f"At most {MAX_RANGE_DAYS} days after check_in."})
    if body.price_min is not None and body.price_max is not None and body.price_min > body.price_max:
        raise _invalid({"price_max": "price_max must be greater than or equal to price_min."})


def to_filters(body: SearchIn) -> repo.Filters:
    return repo.Filters(
        location=body.location, q=body.q, check_in=body.check_in, check_out=body.check_out, guests=body.guests,
        price_min=body.price_min, price_max=body.price_max,
        property_types=tuple(sorted(body.property_types or ())), amenities=tuple(sorted(body.amenities or ())),
        min_rating=body.min_rating)


def normalized(body: SearchIn) -> dict:
    """Canonical form used for the cache key: same meaning -> same key (strategy excluded)."""
    def dec(v):
        return None if v is None else format(Decimal(v).normalize(), "f")
    return {
        "location": body.location.lower() if body.location else None,
        "q": body.q.lower() if body.q else None,
        "check_in": body.check_in.isoformat() if body.check_in else None,
        "check_out": body.check_out.isoformat() if body.check_out else None,
        "guests": body.guests,
        "price_min": dec(body.price_min), "price_max": dec(body.price_max),
        "property_types": sorted(body.property_types or []), "amenities": sorted(body.amenities or []),
        "min_rating": dec(body.min_rating),
        "sort": body.sort, "page": body.page, "page_size": body.page_size,
    }


def filters_digest(body: SearchIn) -> str:
    raw = json.dumps(normalized(body), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run_query(db: Session, body: SearchIn, fulltext: bool) -> dict:
    total, rows = repo.search(db, to_filters(body), body.sort, body.page, body.page_size, fulltext)
    ids = [r.property_id for r in rows]
    amenities, thumbs = repo.amenities_for(db, ids), repo.thumbnails_for(db, ids)
    nights = (body.check_out - body.check_in).days if body.check_in and body.check_out else None
    items = []
    for r in rows:
        item = {
            "property_id": r.property_id, "title": r.title, "property_type": r.property_type, "city": r.city,
            "capacity": r.capacity, "bedrooms": r.bedrooms, "nightly_price": money(r.nightly_price),
            "currency": r.currency, "rating": money_or_none(r.rating), "review_count": r.review_count,
            "amenities": amenities[r.property_id], "thumbnail_url": thumbs.get(r.property_id),
        }
        if nights is not None:
            item["total_before_fees"] = money(Decimal(r.nightly_price) * nights + Decimal(r.cleaning_fee))
        items.append(item)
    return make_page(items, body.page, body.page_size, total).model_dump()


def search(db: Session, cache: PropertyCache, body: SearchIn) -> tuple[dict, str]:
    """(page with search_meta, X-Cache value)."""
    started = time.perf_counter()
    validate(body)
    strategy = body.search_strategy
    if strategy != "cached":
        page, status = run_query(db, body, fulltext=(strategy == "fulltext")), BYPASS
    else:
        key = None
        try:
            key = search_key(cache.search_epoch(), filters_digest(body))
            page = cache.get_json(key)
            status = HIT if page is not None else MISS
        except CacheUnavailable:
            page, status = None, BYPASS
        if page is None:
            page = run_query(db, body, fulltext=False)
            if status == MISS:
                safe(cache.set_json, key, page, settings.search_cache_ttl_s)
    page["search_meta"] = {"strategy": strategy, "cache": status,
                           "query_ms": round((time.perf_counter() - started) * 1000)}
    return page, status
