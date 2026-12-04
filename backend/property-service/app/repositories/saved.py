"""saved_properties access."""
from datetime import datetime

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.models import Property, SavedProperty


def insert_saved(db: Session, guest_id: int, property_id: int, at: datetime) -> None:
    """Raises IntegrityError on the (guest_id, property_id) primary key when already saved."""
    db.execute(insert(SavedProperty).values(guest_id=guest_id, property_id=property_id, saved_at=at))


def delete_saved(db: Session, guest_id: int, property_id: int) -> int:
    return db.execute(delete(SavedProperty).where(SavedProperty.guest_id == guest_id,
                                                  SavedProperty.property_id == property_id)).rowcount


def list_saved(db: Session, guest_id: int, page: int, page_size: int) -> tuple[int, list]:
    where = (SavedProperty.guest_id == guest_id) & (Property.status != "deleted")
    base = select(SavedProperty).join(Property, Property.property_id == SavedProperty.property_id).where(where)
    total = db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
    rows = db.execute(
        select(Property.property_id, Property.title, Property.city, Property.nightly_price, Property.rating,
               SavedProperty.saved_at)
        .join(Property, Property.property_id == SavedProperty.property_id).where(where)
        .order_by(SavedProperty.saved_at.desc(), Property.property_id.desc())
        .limit(page_size).offset((page - 1) * page_size)).all()
    return total, rows
