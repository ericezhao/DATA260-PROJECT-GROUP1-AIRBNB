"""Wire models for the seven Booking operations."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from app.schemas.reservations import (
    BookingAmount, BookingPriceBreakdown, EntityId, GuestCount, ReservationLookup, StayDate,
)
from app.services.status import ReservationStatus
from shared.schemas import PageParams, StrictModel

ActionReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
GuestScope = Literal["upcoming", "past", "cancelled", "all"]


class DeclineRequest(ReservationLookup):
    reason: ActionReason | None = None


class CancelRequest(ReservationLookup):
    cancellation_reason: ActionReason | None = None


class GuestFilter(PageParams):
    scope: GuestScope = "all"


class PropertyFilter(PageParams):
    property_id: EntityId
    status: list[ReservationStatus] | None = None
    date_from: StayDate | None = None
    date_to: StayDate | None = None

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must be on or before date_to")
        return self


class AcceptedBooking(StrictModel):
    reservation_id: UUID
    status: Literal[ReservationStatus.PROCESSING] = ReservationStatus.PROCESSING
    trace_id: UUID


class PropertySummary(StrictModel):
    property_id: EntityId
    title: str | None


class HistoryItem(StrictModel):
    status: ReservationStatus
    at: AwareDatetime
    actor_id: str


class GuestItem(StrictModel):
    reservation_id: UUID
    property: PropertySummary
    check_in: StayDate
    check_out: StayDate
    status: ReservationStatus
    total: BookingAmount | None


class PropertyItem(StrictModel):
    reservation_id: UUID
    guest_id: EntityId
    guest_name: str | None = None
    check_in: StayDate
    check_out: StayDate
    guest_count: GuestCount
    status: ReservationStatus
    total: BookingAmount | None
    booking_datetime: AwareDatetime


class BookingDetails(StrictModel):
    reservation_id: UUID
    property: PropertySummary
    guest_id: EntityId
    host_id: EntityId | None
    check_in: StayDate
    check_out: StayDate
    guest_count: GuestCount
    guest_message: str | None
    booking_datetime: AwareDatetime
    status: ReservationStatus
    price_breakdown: BookingPriceBreakdown | None
    cancellation_reason: str | None
    cancelled_by: str | None
    trace_id: UUID
    status_history: list[HistoryItem]


class ApprovedBooking(StrictModel):
    reservation_id: UUID
    status: Literal[ReservationStatus.APPROVED] = ReservationStatus.APPROVED
    updated_datetime: AwareDatetime


class DeclinedBooking(StrictModel):
    reservation_id: UUID
    status: Literal[ReservationStatus.DECLINED] = ReservationStatus.DECLINED
    updated_datetime: AwareDatetime


class CancelledBooking(StrictModel):
    reservation_id: UUID
    status: Literal[ReservationStatus.CANCELLED] = ReservationStatus.CANCELLED
    cancelled_by: str
    updated_datetime: AwareDatetime


class ProcessingBooking(StrictModel):
    """Internal details retained with the accepted HTTP result until the worker writes."""

    reservation_id: UUID
    property: PropertySummary
    guest_id: EntityId
    host_id: EntityId
    check_in: StayDate
    check_out: StayDate
    guest_count: GuestCount
    guest_message: str | None
    booking_datetime: AwareDatetime
    trace_id: UUID
    actor_id: str
