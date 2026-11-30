"""Authenticated Booking actions using the shared HTTP conventions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import OperationalError, TimeoutError as StorageTimeoutError

from app.database.connection import get_session_factory
from app.schemas.booking_api import (
    AcceptedBooking, ApprovedBooking, BookingDetails, CancelledBooking, CancelRequest, DeclinedBooking,
    DeclineRequest, GuestFilter, GuestItem, PropertyFilter, PropertyItem,
)
from app.schemas.reservations import BookingRequestBody, HostApproval, ReservationLookup
from app.services.booking_events import BookingPublisher, get_booking_publisher
from app.services.bookings import BookingService
from app.services.property_client import PropertyClient, get_property_client
from app.services.status import ReservationStatus as Status
from shared.auth import CurrentUser, require_role
from shared.errors import AppError
from shared.errors.errors import ErrorResponse, validation_fields
from shared.responses import Envelope, ok
from shared.schemas import Page


class BookingRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                fields = validation_fields(exc.errors())
                if self.name in {"by_property", "by_guest"}:
                    raise AppError(422, "INVALID_FILTER", "Invalid reservation filters.", fields) from exc
                if self.name == "request_booking" and fields.keys() <= {"check_in", "check_out"}:
                    raise AppError(422, "INVALID_DATE_RANGE", "Invalid stay dates.", fields) from exc
                raise
            except (OperationalError, StorageTimeoutError) as exc:
                raise AppError(503, "SERVICE_UNAVAILABLE", "Booking storage is temporarily unavailable.") from exc

        return handler


router = APIRouter(
    prefix="/api/v1/bookings", tags=["Booking"], route_class=BookingRoute,
    responses={
        401: {"model": ErrorResponse, "description": "Missing, invalid, expired, or revoked JWT."},
        403: {"model": ErrorResponse, "description": "Role or ownership requirement failed."},
        422: {"model": ErrorResponse, "description": "Invalid request, dates, capacity, or filters."},
        503: {"model": ErrorResponse, "description": "A required dependency is unavailable."},
    },
)
NOT_FOUND = {404: {"model": ErrorResponse, "description": "Required property or reservation was not found."}}
WRITE_ERRORS = {
    **NOT_FOUND,
    409: {"model": ErrorResponse, "description": "Idempotency, lifecycle, or cancellation window conflict."},
}
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key", description="UUID reused for retries of this action.")]


def _booking_service(role_dependency):
    def service(
        request: Request,
        properties: Annotated[PropertyClient, Depends(get_property_client)],
        publisher: Annotated[BookingPublisher, Depends(get_booking_publisher)],
        user: Annotated[CurrentUser, Depends(role_dependency)],
    ) -> BookingService:
        return BookingService(get_session_factory(), properties, publisher, request, user)

    return service


GuestService = Annotated[BookingService, Depends(_booking_service(require_role("guest")))]
HostService = Annotated[BookingService, Depends(_booking_service(require_role("host")))]
PartyService = Annotated[BookingService, Depends(_booking_service(require_role("guest", "host")))]


def _write_response(result: tuple[int, dict]) -> JSONResponse:
    status, envelope = result
    return JSONResponse(envelope, status_code=status)


@router.post("/request", status_code=202, response_model=Envelope[AcceptedBooking], responses=WRITE_ERRORS)
def request_booking(body: BookingRequestBody, key: IdempotencyKey, service: GuestService):
    """Accept a guest request after the event has been durably staged."""
    return _write_response(service.request_booking(key, body))


@router.post("/get", response_model=Envelope[BookingDetails], responses=NOT_FOUND)
def get_booking(body: ReservationLookup, service: PartyService):
    """Return the reservation, price snapshot, and history to a reservation party."""
    return ok(service.get_booking(body.reservation_id), service.request)


@router.post("/byProperty", response_model=Envelope[Page[PropertyItem]], responses=NOT_FOUND)
def by_property(body: PropertyFilter, service: HostService):
    """List an owned property's reservations in ascending check-in order."""
    return ok(service.by_property(body), service.request)


@router.post("/byGuest", response_model=Envelope[Page[GuestItem]])
def by_guest(body: GuestFilter, service: GuestService):
    """List the authenticated guest's reservations by scope."""
    return ok(service.by_guest(body), service.request)


@router.post("/approve", response_model=Envelope[ApprovedBooking], responses=WRITE_ERRORS)
def approve(body: HostApproval, key: IdempotencyKey, service: HostService):
    """Approve a pending reservation while retaining its existing nightly holds."""
    return _write_response(service.change_status(key, body, Status.APPROVED))


@router.post("/decline", response_model=Envelope[DeclinedBooking], responses=WRITE_ERRORS)
def decline(body: DeclineRequest, key: IdempotencyKey, service: HostService):
    """Decline a pending reservation and release its nightly holds."""
    return _write_response(service.change_status(key, body, Status.DECLINED, reason=body.reason))


@router.post("/cancel", response_model=Envelope[CancelledBooking], responses=WRITE_ERRORS)
def cancel(body: CancelRequest, key: IdempotencyKey, service: PartyService):
    """Cancel an eligible reservation before its check-in date."""
    return _write_response(service.change_status(key, body, Status.CANCELLED, reason=body.cancellation_reason))
