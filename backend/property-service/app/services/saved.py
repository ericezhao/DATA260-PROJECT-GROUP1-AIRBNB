"""save / unsave / saved (API doc 7.3). Scoped to the guest_id in the token."""
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.kafka import events
from app.kafka.producer import Publisher, publish_or_fail
from app.repositories import properties as prop_repo
from app.repositories import saved as repo
from app.services.errors import property_not_found
from app.services.formatting import money, money_or_none, utc_z
from shared.auth import CurrentUser
from shared.errors import AppError
from shared.kafka.topics import PROPERTY_SAVED, PROPERTY_UNSAVED
from shared.schemas import make_page


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def already_saved() -> AppError:
    return AppError(409, "ALREADY_SAVED", "You already saved this property.")


def save(db: Session, pub: Publisher, user: CurrentUser, property_id: int, trace_id: str) -> dict:
    guest_id, now = int(user.user_id), _now()
    try:
        found = prop_repo.get_status_and_host(db, property_id)
        if found is None or found[0] != "active":      # draft/inactive/deleted are not visible to guests
            raise property_not_found()
        if prop_repo.is_saved(db, guest_id, property_id):
            raise already_saved()
        try:
            repo.insert_saved(db, guest_id, property_id, now)
            db.flush()
        except IntegrityError:
            raise already_saved() from None              # concurrent double-click
        publish_or_fail(pub, PROPERTY_SAVED, events.property_saved(
            property_id=property_id, guest_id=guest_id, at=now, saved=True, trace_id=trace_id), str(property_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"property_id": property_id, "saved_at": utc_z(now)}


def unsave(db: Session, pub: Publisher, user: CurrentUser, property_id: int, trace_id: str) -> None:
    guest_id = int(user.user_id)
    try:
        if repo.delete_saved(db, guest_id, property_id) == 0:
            raise AppError(404, "SAVED_PROPERTY_NOT_FOUND", "This property is not in your saved list.")
        publish_or_fail(pub, PROPERTY_UNSAVED, events.property_saved(
            property_id=property_id, guest_id=guest_id, at=_now(), saved=False, trace_id=trace_id), str(property_id))
        db.commit()
    except Exception:
        db.rollback()
        raise


def saved_list(db: Session, user: CurrentUser, page: int, page_size: int) -> dict:
    total, rows = repo.list_saved(db, int(user.user_id), page, page_size)
    items = [{"property_id": r.property_id, "title": r.title, "city": r.city, "nightly_price": money(r.nightly_price),
              "rating": money_or_none(r.rating), "saved_at": utc_z(r.saved_at)} for r in rows]
    return make_page(items, page, page_size, total).model_dump()
