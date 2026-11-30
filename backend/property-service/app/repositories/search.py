"""Search SQL (SQLAlchemy Core, bound parameters only).

indexed / cached : WHERE city = :location (utf8mb4_0900_ai_ci is case-insensitive, so the
                   (city, status, nightly_price) index is used) ... q -> LIKE on title/description
fulltext         : same filters, q -> MATCH(title, description) AGAINST (:q IN NATURAL LANGUAGE MODE)
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.orm import Session

from app.models import AvailabilityBlock, Property, PropertyAmenity, PropertyPhoto

UNAVAILABLE = ("blocked", "held", "booked")


@dataclass(frozen=True)
class Filters:
    location: Optional[str] = None
    q: Optional[str] = None
    check_in: Optional[date] = None
    check_out: Optional[date] = None
    guests: Optional[int] = None
    price_min: Optional[Decimal] = None
    price_max: Optional[Decimal] = None
    property_types: tuple = ()
    amenities: tuple = ()
    min_rating: Optional[Decimal] = None


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def conditions(f: Filters, fulltext: bool) -> list:
    p = Property
    cond = [p.status == "active"]
    if f.location:
        cond.append(p.city == f.location)
    if f.guests is not None:
        cond.append(p.capacity >= f.guests)
    if f.price_min is not None:
        cond.append(p.nightly_price >= f.price_min)
    if f.price_max is not None:
        cond.append(p.nightly_price <= f.price_max)
    if f.property_types:
        cond.append(p.property_type.in_(f.property_types))
    if f.min_rating is not None:
        cond.append(p.rating >= f.min_rating)
    for amenity in f.amenities:  # every requested amenity present
        cond.append(exists().where(PropertyAmenity.property_id == p.property_id, PropertyAmenity.amenity == amenity))
    if f.check_in is not None and f.check_out is not None:
        cond.append(~exists().where(
            AvailabilityBlock.property_id == p.property_id,
            AvailabilityBlock.start_date < f.check_out,
            AvailabilityBlock.end_date > f.check_in,
            AvailabilityBlock.status.in_(UNAVAILABLE)))
    if f.q:
        if fulltext:
            cond.append(text("MATCH (properties.title, properties.description) AGAINST (:q IN NATURAL LANGUAGE MODE)")
                        .bindparams(q=f.q))
        else:
            pattern = f"%{_like_escape(f.q)}%"
            cond.append(or_(p.title.like(pattern, escape="\\"), p.description.like(pattern, escape="\\")))
    return cond


ORDER = {
    "relevance": [Property.rating.desc(), Property.review_count.desc(), Property.property_id.asc()],
    "rating": [Property.rating.desc(), Property.review_count.desc(), Property.property_id.asc()],
    "price_asc": [Property.nightly_price.asc(), Property.property_id.asc()],
    "price_desc": [Property.nightly_price.desc(), Property.property_id.asc()],
}


def search(db: Session, f: Filters, sort: str, page: int, page_size: int, fulltext: bool) -> tuple[int, list]:
    where = and_(*conditions(f, fulltext))
    total = db.execute(select(func.count()).select_from(Property).where(where)).scalar_one()
    if total == 0:
        return 0, []
    rows = db.execute(
        select(Property.property_id, Property.title, Property.property_type, Property.city, Property.capacity,
               Property.bedrooms, Property.nightly_price, Property.cleaning_fee, Property.currency, Property.rating,
               Property.review_count)
        .where(where).order_by(*ORDER[sort]).limit(page_size).offset((page - 1) * page_size)
    ).all()
    return total, rows


def amenities_for(db: Session, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {i: [] for i in ids}
    if ids:
        for pid, amenity in db.execute(select(PropertyAmenity.property_id, PropertyAmenity.amenity)
                                       .where(PropertyAmenity.property_id.in_(ids))):
            out[pid].append(amenity)
    return {k: sorted(v) for k, v in out.items()}


def thumbnails_for(db: Session, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    return dict(db.execute(select(PropertyPhoto.property_id, PropertyPhoto.url)
                           .where(PropertyPhoto.property_id.in_(ids), PropertyPhoto.position == 1)).all())


