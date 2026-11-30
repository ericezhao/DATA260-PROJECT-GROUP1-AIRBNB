"""Listing reads used by /properties/get and the media route."""
from datetime import date
from typing import Optional

from sqlalchemy import exists, select
from sqlalchemy.orm import Session, selectinload

from app.models import AvailabilityBlock, Property, PropertyPhoto, SavedProperty

UNAVAILABLE_STATUSES = ("blocked", "held", "booked")


def get_property(db: Session, property_id: int) -> Optional[Property]:
    return db.execute(
        select(Property)
        .where(Property.property_id == property_id)
        .options(selectinload(Property.amenities), selectinload(Property.photos))
    ).scalar_one_or_none()


def get_status_and_host(db: Session, property_id: int) -> Optional[tuple[str, int]]:
    row = db.execute(select(Property.status, Property.host_id).where(Property.property_id == property_id)).first()
    return None if row is None else (row[0], row[1])


def has_overlapping_block(db: Session, property_id: int, start: date, end: date) -> bool:
    """Any blocked/held/booked block intersecting [start, end) (end exclusive on both sides)."""
    return bool(db.execute(select(exists().where(
        AvailabilityBlock.property_id == property_id,
        AvailabilityBlock.start_date < end,
        AvailabilityBlock.end_date > start,
        AvailabilityBlock.status.in_(UNAVAILABLE_STATUSES),
    ))).scalar())


def guest_has_booked_block(db: Session, property_id: int, guest_id: int) -> bool:
    """True if the guest holds an approved reservation (booked block) on this property."""
    return bool(db.execute(select(exists().where(
        AvailabilityBlock.property_id == property_id,
        AvailabilityBlock.guest_id == guest_id,
        AvailabilityBlock.status == "booked",
    ))).scalar())


def is_saved(db: Session, guest_id: int, property_id: int) -> bool:
    return bool(db.execute(select(exists().where(
        SavedProperty.guest_id == guest_id, SavedProperty.property_id == property_id))).scalar())


def get_photo_file(db: Session, property_id: int, position: int) -> Optional[str]:
    """file_key of a photo whose listing is not deleted."""
    return db.execute(
        select(PropertyPhoto.file_key)
        .join(Property, Property.property_id == PropertyPhoto.property_id)
        .where(PropertyPhoto.property_id == property_id, PropertyPhoto.position == position,
               Property.status != "deleted")
    ).scalar_one_or_none()
