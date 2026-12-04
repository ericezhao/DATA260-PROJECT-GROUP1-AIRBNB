"""Saved properties (API doc 7.3). Guest only; scoped to the guest_id in the token."""
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.database.session import get_session
from app.kafka.producer import Publisher, get_publisher
from app.routes.openapi_docs import (
    ALREADY_SAVED, AUTH, BROKER_DOWN, NO_CONTENT, PROPERTY_NOT_FOUND, ROLE_FORBIDDEN, SAVED_NOT_FOUND, VALIDATION,
    errors, ok_doc,
)
from app.schemas.listings import PropertyIdIn
from app.schemas.saved import SavedListIn, SavedOut, SavedPage
from app.services import saved as svc
from shared.auth import CurrentUser, require_role
from shared.errors import get_trace_id
from shared.responses import Envelope, ok

router = APIRouter(prefix="/properties", tags=["saved properties"])


@router.post(
    "/save", status_code=201, summary="Save a property",
    description="Guest only. The listing must be visible (active). Unique (guest_id, property_id): a second save "
                "returns 409 ALREADY_SAVED. Publishes `property.saved` (user-counters increments "
                "saved_properties_count); Kafka down → 503 BROKER_UNAVAILABLE and nothing is stored.",
    responses={**ok_doc(Envelope[SavedOut], status=201),
               **errors(*AUTH, ROLE_FORBIDDEN, PROPERTY_NOT_FOUND, ALREADY_SAVED, VALIDATION, BROKER_DOWN)},
)
def save(body: PropertyIdIn, request: Request, db: Session = Depends(get_session),
         pub: Publisher = Depends(get_publisher), user: CurrentUser = Depends(require_role("guest"))):
    return ok(svc.save(db, pub, user, body.property_id, get_trace_id(request)), request)


@router.post(
    "/unsave", status_code=204, summary="Remove a saved property",
    description="Guest only. Publishes `property.unsaved`.",
    responses={**NO_CONTENT, **errors(*AUTH, ROLE_FORBIDDEN, SAVED_NOT_FOUND, VALIDATION, BROKER_DOWN)},
)
def unsave(body: PropertyIdIn, request: Request, db: Session = Depends(get_session),
           pub: Publisher = Depends(get_publisher), user: CurrentUser = Depends(require_role("guest"))):
    svc.unsave(db, pub, user, body.property_id, get_trace_id(request))
    return Response(status_code=204)


@router.post(
    "/saved", summary="List my saved properties",
    description="Guest only. Newest first. Deleted listings are omitted.",
    responses={**ok_doc(Envelope[SavedPage]), **errors(*AUTH, ROLE_FORBIDDEN, VALIDATION)},
)
def saved(body: SavedListIn, request: Request, db: Session = Depends(get_session),
          user: CurrentUser = Depends(require_role("guest"))):
    return ok(svc.saved_list(db, user, body.page, body.page_size), request)
