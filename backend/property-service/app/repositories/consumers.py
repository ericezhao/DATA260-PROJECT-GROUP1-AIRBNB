"""SQL used by the Kafka consumers."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from app.models import AvailabilityBlock, Property


def lock_listing(db: Session, property_id: int) -> Optional[Property]:
    return db.execute(select(Property).where(Property.property_id == property_id).with_for_update()).scalar_one_or_none()


def block_by_reservation(db: Session, reservation_id: str) -> Optional[AvailabilityBlock]:
    return db.execute(select(AvailabilityBlock).where(AvailabilityBlock.reservation_id == reservation_id)
                      .with_for_update()).scalar_one_or_none()


def insert_booking_block(db: Session, *, property_id: int, start: date, end: date, status: str,
                         reservation_id: str, guest_id: int) -> None:
    db.execute(insert(AvailabilityBlock).values(property_id=property_id, start_date=start, end_date=end,
                                                status=status, source="booking", reservation_id=reservation_id,
                                                guest_id=guest_id))


def set_block_status(db: Session, availability_id: int, status: str) -> None:
    db.execute(update(AvailabilityBlock).where(AvailabilityBlock.availability_id == availability_id)
               .values(status=status))


def delete_block(db: Session, availability_id: int) -> None:
    db.execute(delete(AvailabilityBlock).where(AvailabilityBlock.availability_id == availability_id))


def bump_availability_version(db: Session, property_id: int) -> int:
    db.execute(update(Property).where(Property.property_id == property_id)
               .values(availability_version=Property.availability_version + 1)
               .execution_options(synchronize_session=False))
    return db.execute(select(Property.availability_version).where(Property.property_id == property_id)).scalar_one()


def apply_review(db: Session, p: Property, rating: int) -> tuple[Decimal, int]:
    """New average including this review (2 decimals) and review_count + 1. version is not changed."""
    count = p.review_count or 0
    total = (Decimal(p.rating) * count) if p.rating is not None else Decimal(0)
    new_count = count + 1
    new_rating = ((total + rating) / new_count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    db.execute(update(Property).where(Property.property_id == p.property_id)
               .values(rating=new_rating, review_count=new_count, updated_datetime=Property.updated_datetime)
               .execution_options(synchronize_session=False))
    return new_rating, new_count
