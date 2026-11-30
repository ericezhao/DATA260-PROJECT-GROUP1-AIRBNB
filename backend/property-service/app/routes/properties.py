"""Listing routes (API doc 7.1). Thin HTTP layer: validation in schemas, rules in services."""
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy.orm import Session

from app.cache.redis_cache import PropertyCache, get_cache
from app.database.session import get_session
from app.kafka import events
from app.kafka.producer import Publisher, get_publisher, publish_best_effort
from app.routes.openapi_docs import (
    AUTH, BROKER_DOWN, FIELD_NOT_EDITABLE, INVALID_DATE_RANGE, NO_CONTENT, NOT_OWNER, PROPERTY_NOT_FOUND,
    ROLE_FORBIDDEN, UPCOMING, VALIDATION, VERSION_CONFLICT, X_CACHE, errors, ok_doc,
)
from app.schemas.listings import CreatedOut, CreatePropertyIn, PropertyIdIn, UpdatedOut, UpdatePropertyIn
from app.schemas.properties import GetPropertyIn, PropertyDetailOut
from app.services import listings
from app.services import properties as svc
from app.services.hosts import HostDirectory, get_host_directory
from shared.auth import CurrentUser, get_current_user, require_role
from shared.errors import get_request_id, get_trace_id
from shared.kafka.topics import PROPERTY_VIEWED
from shared.responses import Envelope, ok

router = APIRouter(prefix="/properties", tags=["properties"])


@router.post(
    "/get", summary="Property details",
    description=(
        "Any signed-in user. Deleted listings return 404 for everyone; draft and inactive listings return 404 to "
        "everyone except the owning host. Street `line1` and `postal_code` are shown only to the owner and to guests "
        "with an approved reservation. `available_for_dates` and `price_estimate` appear only when both dates are "
        "supplied. `host.name` / `host.verification_status` come from user-service and are null if it is unavailable. "
        "`photos` lists the listing photos by position. The shared part is cached as `property:{id}` for 600 s "
        "(`X-Cache: HIT | MISS | BYPASS`). Publishes `property.viewed` (source `detail`) when the caller is a guest."),
    responses={**ok_doc(Envelope[PropertyDetailOut], headers=X_CACHE),
               **errors(*AUTH, PROPERTY_NOT_FOUND, INVALID_DATE_RANGE, VALIDATION)},
)
def get_property(body: GetPropertyIn, request: Request, response: Response, background: BackgroundTasks,
                 db: Session = Depends(get_session), cache: PropertyCache = Depends(get_cache),
                 hosts: HostDirectory = Depends(get_host_directory), pub: Publisher = Depends(get_publisher),
                 user: CurrentUser = Depends(get_current_user)):
    trace_id = get_trace_id(request)
    data, cache_status = svc.get_detail(db, cache, hosts, user, body.property_id, body.check_in, body.check_out,
                                        trace_id=trace_id)
    response.headers["X-Cache"] = cache_status
    if user.role == "guest":
        env = events.property_viewed(property_id=body.property_id, guest_id=int(user.user_id), trace_id=trace_id,
                                     request_id=get_request_id(request), check_in=body.check_in,
                                     check_out=body.check_out, source="detail")
        background.add_task(publish_best_effort, pub, PROPERTY_VIEWED, env, str(body.property_id))
    return ok(data, request)


@router.post(
    "/create", status_code=201, summary="Create a listing (host)",
    description=(
        "Host only; `host_id` comes from the token. title 5-120 characters, description up to 5000, status `draft` "
        "or `active`. `amenities` and `photos` are optional; `photos` are pool file names "
        "(`<property_type>_<nn>.jpg`, see GET /media/pool/{file_key}) attached in the given order. rating starts "
        "null and review_count 0. Publishes `property.created` (key property_id) before committing: if Kafka is "
        "unavailable nothing is stored (503 BROKER_UNAVAILABLE). Increments the search cache epoch."),
    responses={**ok_doc(Envelope[CreatedOut], status=201), **errors(*AUTH, ROLE_FORBIDDEN, VALIDATION, BROKER_DOWN)},
)
def create_property(body: CreatePropertyIn, request: Request, db: Session = Depends(get_session),
                    cache: PropertyCache = Depends(get_cache), pub: Publisher = Depends(get_publisher),
                    user: CurrentUser = Depends(require_role("host"))):
    return ok(listings.create(db, cache, pub, user, body, get_trace_id(request)), request)


@router.post(
    "/update", summary="Update supplied fields of an owned listing",
    description=(
        "Owning host only. `version` is required (optimistic locking): a stale version returns 409 "
        "VERSION_CONFLICT with `current_version` in error.fields. Omitted fields do not change; `amenities` and "
        "`photos` replace the whole list, `address` the whole object. host_id, rating, review_count and "
        "created_datetime are not editable (422 FIELD_NOT_EDITABLE); `deleted` is set only by /properties/delete. "
        "Publishes `property.updated` with `changed_fields` (plus new nightly_price/status/amenities when they "
        "changed). `property:{id}` is deleted from Redis and the search epoch incremented after the MySQL commit, "
        "so stale prices are never served. A request that changes nothing returns the current version."),
    responses={**ok_doc(Envelope[UpdatedOut]),
               **errors(*AUTH, ROLE_FORBIDDEN, NOT_OWNER, PROPERTY_NOT_FOUND, VERSION_CONFLICT, VALIDATION,
                        FIELD_NOT_EDITABLE, BROKER_DOWN)},
)
def update_property(body: UpdatePropertyIn, request: Request, db: Session = Depends(get_session),
                    cache: PropertyCache = Depends(get_cache), pub: Publisher = Depends(get_publisher),
                    user: CurrentUser = Depends(require_role("host"))):
    return ok(listings.update_listing(db, cache, pub, user, body, get_trace_id(request)), request)


@router.post(
    "/delete", status_code=204, summary="Soft-delete an owned listing",
    description=(
        "Owning host only. Sets status `deleted`. Rejected with 409 PROPERTY_HAS_UPCOMING_RESERVATIONS while any "
        "held or booked block ends after today. Publishes `property.deleted`. Saved entries remain but the listing "
        "no longer appears in search, detail or saved lists."),
    responses={**NO_CONTENT, **errors(*AUTH, ROLE_FORBIDDEN, NOT_OWNER, PROPERTY_NOT_FOUND, UPCOMING, VALIDATION,
                                      BROKER_DOWN)},
)
def delete_property(body: PropertyIdIn, request: Request, db: Session = Depends(get_session),
                    cache: PropertyCache = Depends(get_cache), pub: Publisher = Depends(get_publisher),
                    user: CurrentUser = Depends(require_role("host"))):
    listings.delete_listing(db, cache, pub, user, body.property_id, get_trace_id(request))
    return Response(status_code=204)
