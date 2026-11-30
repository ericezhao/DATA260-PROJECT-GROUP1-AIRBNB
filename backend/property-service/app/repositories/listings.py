"""Listing writes and the host's own listing search."""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import and_, case, delete, exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.models import AvailabilityBlock, Property, PropertyAmenity, PropertyPhoto


def lock_property(db: Session, property_id: int) -> Optional[Property]:
    """SELECT ... FOR UPDATE: serializes writers of one listing for the rest of the transaction."""
    return db.execute(select(Property).where(Property.property_id == property_id).with_for_update()).scalar_one_or_none()


def get_plain(db: Session, property_id: int) -> Optional[Property]:
    return db.execute(select(Property).where(Property.property_id == property_id)).scalar_one_or_none()


def replace_amenities(db: Session, property_id: int, amenities: list[str]) -> None:
    db.execute(delete(PropertyAmenity).where(PropertyAmenity.property_id == property_id))
    if amenities:
        db.add_all(PropertyAmenity(property_id=property_id, amenity=a) for a in sorted(set(amenities)))


def replace_photos(db: Session, property_id: int, file_keys: list[str]) -> None:
    db.execute(delete(PropertyPhoto).where(PropertyPhoto.property_id == property_id))
    db.flush()
    db.add_all(PropertyPhoto(property_id=property_id, position=i, file_key=k,
                             url=f"/media/properties/{property_id}/{i}.jpg") for i, k in enumerate(file_keys, start=1))


def current_amenities(db: Session, property_id: int) -> list[str]:
    return sorted(db.execute(select(PropertyAmenity.amenity)
                             .where(PropertyAmenity.property_id == property_id)).scalars())


def current_photo_keys(db: Session, property_id: int) -> list[str]:
    return list(db.execute(select(PropertyPhoto.file_key).where(PropertyPhoto.property_id == property_id)
                           .order_by(PropertyPhoto.position)).scalars())


def update_if_version(db: Session, property_id: int, expected_version: int, values: dict) -> int:
    """Optimistic lock: one UPDATE ... WHERE version = :expected. Returns rows changed (0 = conflict)."""
    return db.execute(
        update(Property)
        .where(Property.property_id == property_id, Property.version == expected_version,
               Property.status != "deleted")
        .values(**values, version=Property.version + 1)
        .execution_options(synchronize_session=False)
    ).rowcount


def has_future_reservation_blocks(db: Session, property_id: int, today: date) -> bool:
    return bool(db.execute(select(exists().where(
        AvailabilityBlock.property_id == property_id,
        AvailabilityBlock.status.in_(("held", "booked")),
        AvailabilityBlock.end_date > today))).scalar())


def soft_delete(db: Session, property_id: int, now: datetime) -> None:
    db.execute(update(Property).where(Property.property_id == property_id)
               .values(status="deleted", version=Property.version + 1, updated_datetime=now)
               .execution_options(synchronize_session=False))


def by_host(db: Session, host_id: int, *, q: Optional[str], statuses: Optional[list[str]], city: Optional[str],
            page: int, page_size: int, today: date) -> tuple[int, list]:
    cond = [Property.host_id == host_id]
    cond.append(Property.status.in_(statuses) if statuses else Property.status != "deleted")
    if city:
        cond.append(Property.city == city)          # case-insensitive collation
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        cond.append(or_(Property.title.like(pattern, escape="\\"), Property.description.like(pattern, escape="\\")))
    where = and_(*cond)
    total = db.execute(select(func.count()).select_from(Property).where(where)).scalar_one()
    booked_nights = (
        select(func.coalesce(func.sum(func.datediff(
            AvailabilityBlock.end_date,
            case((AvailabilityBlock.start_date > today, AvailabilityBlock.start_date), else_=today))), 0))
        .where(AvailabilityBlock.property_id == Property.property_id, AvailabilityBlock.status == "booked",
               AvailabilityBlock.end_date > today)
        .correlate(Property).scalar_subquery()
    )
    rows = db.execute(
        select(Property.property_id, Property.title, Property.status, Property.nightly_price, Property.rating,
               Property.review_count, booked_nights.label("upcoming_booked_nights"), Property.version)
        .where(where).order_by(Property.updated_datetime.desc(), Property.property_id.desc())
        .limit(page_size).offset((page - 1) * page_size)
    ).all()
    return total, rows
