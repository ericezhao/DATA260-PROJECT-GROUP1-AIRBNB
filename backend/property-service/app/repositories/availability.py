"""availability_blocks access."""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.orm import Session

from app.models import AvailabilityBlock, Property

RESERVATION_STATUSES = ("held", "booked")


def blocks_in_window(db: Session, property_id: int, start: date, end: date) -> list[AvailabilityBlock]:
    return list(db.execute(select(AvailabilityBlock).where(
        AvailabilityBlock.property_id == property_id, AvailabilityBlock.start_date < end,
        AvailabilityBlock.end_date > start).order_by(AvailabilityBlock.start_date,
                                                     AvailabilityBlock.availability_id)).scalars())


def current_and_future_ranges(db: Session, property_id: int, today: date) -> list[dict]:
    rows = db.execute(select(AvailabilityBlock.start_date, AvailabilityBlock.end_date).where(
        AvailabilityBlock.property_id == property_id, AvailabilityBlock.end_date > today)
        .order_by(AvailabilityBlock.start_date, AvailabilityBlock.end_date)).all()
    return [{"start_date": s.isoformat(), "end_date": e.isoformat()} for s, e in rows]


def compare_and_increment(db: Session, property_id: int, expected: int) -> int:
    """The conflict rule (spec 13.3): one UPDATE ... WHERE availability_version = :expected.
    The row lock it takes makes a concurrent writer wait, then match 0 rows."""
    return db.execute(
        update(Property)
        .where(Property.property_id == property_id, Property.availability_version == expected,
               Property.status != "deleted")
        .values(availability_version=Property.availability_version + 1)
        .execution_options(synchronize_session=False)).rowcount


def get_block(db: Session, property_id: int, availability_id: int) -> Optional[AvailabilityBlock]:
    return db.execute(select(AvailabilityBlock).where(
        AvailabilityBlock.availability_id == availability_id,
        AvailabilityBlock.property_id == property_id)).scalar_one_or_none()


def delete_block(db: Session, availability_id: int) -> None:
    db.execute(delete(AvailabilityBlock).where(AvailabilityBlock.availability_id == availability_id))


def overlapping_reservation(db: Session, property_id: int, start: date, end: date) -> Optional[AvailabilityBlock]:
    return db.execute(select(AvailabilityBlock).where(
        AvailabilityBlock.property_id == property_id, AvailabilityBlock.status.in_(RESERVATION_STATUSES),
        AvailabilityBlock.start_date < end, AvailabilityBlock.end_date > start).limit(1)).scalar_one_or_none()


def first_reservation_night(db: Session, property_id: int, start: date, end: date) -> Optional[date]:
    """First night in [start, end) held in booking-service's reservation_nights, or None.

    Why: a booking hold is written to reservation_nights first and reaches availability_blocks only later,
    through the booking.pending consumer, so checking availability_blocks alone lets a host block commit on
    nights the booking worker has just held. Read-only access to this table was agreed with the Booking owner;
    property-service never writes it.

    Lock order: the caller already holds the listing's properties row X lock (compare_and_increment); the booking
    worker takes the same row FOR SHARE before it checks host blocks and inserts its nights. That row lock alone
    serializes same-listing work, so this read takes no locks: under REPEATABLE READ a locking read (FOR SHARE)
    takes next-key/gap locks on the (property_id, night_date) index, which can reach a neighbouring listing's
    range and deadlock with its booking (MySQL 1213). The caller runs at READ COMMITTED, so this plain read sees
    every hold committed before the row lock was granted.
    """
    return db.execute(text(
        "SELECT night_date FROM reservation_nights WHERE property_id = :pid AND night_date >= :start "
        "AND night_date < :end ORDER BY night_date LIMIT 1"),
        {"pid": property_id, "start": start, "end": end}).scalar()


def insert_host_block(db: Session, property_id: int, start: date, end: date, note: Optional[str],
                      now: datetime) -> int:
    return db.execute(insert(AvailabilityBlock).values(
        property_id=property_id, start_date=start, end_date=end, status="blocked", source="host",
        note=note, updated_datetime=now)).inserted_primary_key[0]
