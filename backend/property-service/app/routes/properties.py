"""Listing routes (API doc 7.1). Thin HTTP layer: validation in schemas, rules in services."""
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy.orm import Session

from app.cache.redis_cache import PropertyCache, get_cache
from app.database.session import get_session
from app.kafka import events
from app.kafka.producer import Publisher, get_publisher, publish_best_effort
from app.routes.openapi_docs import AUTH, INVALID_DATE_RANGE, PROPERTY_NOT_FOUND, VALIDATION, X_CACHE, errors, ok_doc
from app.schemas.properties import GetPropertyIn, PropertyDetailOut
from app.services import properties as svc
from app.services.hosts import HostDirectory, get_host_directory
from shared.auth import CurrentUser, get_current_user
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
