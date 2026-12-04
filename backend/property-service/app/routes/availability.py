"""Availability (API doc 7.4)."""
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.cache.redis_cache import PropertyCache, get_cache
from app.database.session import get_session
from app.kafka.producer import Publisher, get_publisher
from app.routes.openapi_docs import (
    AUTH, AVAIL_CONFLICT, AVAIL_NOT_FOUND, BROKER_DOWN, INVALID_DATE_RANGE, NOT_OWNER, OVERLAPS, PROPERTY_NOT_FOUND,
    ROLE_FORBIDDEN, VALIDATION, X_CACHE, errors, ok_doc,
)
from app.schemas.availability import AvailabilityIn, AvailabilityOut, AvailabilityUpdateIn, AvailabilityUpdateOut
from app.services import availability as svc
from shared.auth import CurrentUser, get_current_user, require_role
from shared.errors import get_trace_id
from shared.responses import Envelope, ok

router = APIRouter(prefix="/properties", tags=["availability"])


@router.post(
    "/availability", summary="Read unavailable ranges for a date window",
    description=(
        "Any signed-in user. Window `[start_date, end_date)` at most 365 days (else 422 INVALID_DATE_RANGE). "
        "Returns every block overlapping the window. Guests and other non-owners receive start_date, end_date "
        "and status `unavailable` only; the owning host also gets availability_id, status (blocked/held/booked), "
        "source and updated_datetime. Draft/inactive listings are visible only to the owner. Cached as "
        "`availability:{property_id}:{start_date}_{end_date}` (300 s), deleted on every availability change "
        "(`X-Cache: HIT | MISS | BYPASS`)."),
    responses={**ok_doc(Envelope[AvailabilityOut], headers=X_CACHE),
               **errors(*AUTH, PROPERTY_NOT_FOUND, INVALID_DATE_RANGE, VALIDATION)},
)
def availability(body: AvailabilityIn, request: Request, response: Response, db: Session = Depends(get_session),
                 cache: PropertyCache = Depends(get_cache), user: CurrentUser = Depends(get_current_user)):
    data, status = svc.read(db, cache, user, body.property_id, body.start_date, body.end_date)
    response.headers["X-Cache"] = status
    return ok(data, request)


@router.post(
    "/availability/update", summary="Block or unblock dates on an owned listing",
    description=(
        "Owning host only. Conflict policy (spec 13.3): `availability_version` is compared and incremented in one "
        "`UPDATE ... WHERE availability_version = expected_version`; the losing concurrent writer receives 409 "
        "AVAILABILITY_VERSION_CONFLICT with `current_version` and must re-read before retrying. Hosts cannot "
        "create a block overlapping held or booked dates and cannot unblock booking-sourced blocks "
        "(409 OVERLAPS_RESERVATION): booking blocks always win. Block dates: start today or later, end after "
        "start (422 INVALID_DATE_RANGE). All changes apply atomically. Publishes `availability.updated` "
        "(cause host_update, all current and future unavailable ranges); availability and search caches are "
        "invalidated after the commit."),
    responses={**ok_doc(Envelope[AvailabilityUpdateOut]),
               **errors(*AUTH, ROLE_FORBIDDEN, NOT_OWNER, PROPERTY_NOT_FOUND, AVAIL_NOT_FOUND, AVAIL_CONFLICT,
                        OVERLAPS, INVALID_DATE_RANGE, VALIDATION, BROKER_DOWN)},
)
def availability_update(body: AvailabilityUpdateIn, request: Request, db: Session = Depends(get_session),
                        cache: PropertyCache = Depends(get_cache), pub: Publisher = Depends(get_publisher),
                        user: CurrentUser = Depends(require_role("host"))):
    return ok(svc.update(db, cache, pub, user, body, get_trace_id(request)), request)
