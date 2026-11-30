"""Booking contracts shared by later API and worker code."""

import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    BeforeValidator, ConfigDict, Field, StrictInt, WithJsonSchema, field_validator, model_validator,
)

from app.services.pricing import MAX_AMOUNT, MAX_NIGHTS, night_count
from app.services.status import ReservationStatus
from shared.schemas import Currency, Money, Page, PageParams, StrictModel


def _check_date(value: object) -> object:
    if type(value) is date or (isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)):
        return value
    raise ValueError("Date must be in YYYY-MM-DD format")


def _check_amount(value: object) -> object:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value):
        return value
    raise ValueError("Amount must be a decimal string")


StayDate = Annotated[date, BeforeValidator(_check_date)]
BookingAmount = Annotated[
    Money, Field(ge=0, le=MAX_AMOUNT), BeforeValidator(_check_amount),
    WithJsonSchema({"type": "string", "examples": ["189.00"]}, mode="validation"),
]
EntityId = Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]
GuestCount = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
Reason = Annotated[str, Field(min_length=1, max_length=1000)]


class BookingRequestBody(StrictModel):
    property_id: EntityId
    check_in: StayDate
    check_out: StayDate
    guest_count: GuestCount
    guest_message: str | None = Field(default=None, max_length=1000)


class BookingRequest(BookingRequestBody):
    @field_validator("check_in")
    @classmethod
    def check_in_is_upcoming(cls, value: date) -> date:
        if value < datetime.now(timezone.utc).date():
            raise ValueError("check_in must be today or later")
        return value

    @model_validator(mode="after")
    def validate_stay(self) -> Self:
        night_count(self.check_in, self.check_out)
        return self


class ReservationLookup(StrictModel):
    reservation_id: UUID


class HostApproval(ReservationLookup):
    pass


class HostDecline(ReservationLookup):
    reason: Reason | None = None


class Cancellation(ReservationLookup):
    reason: Reason | None = None


class GuestReservationListing(PageParams):
    status: ReservationStatus | None = None


class HostPropertyReservationListing(GuestReservationListing):
    property_id: EntityId


class BookingPriceBreakdown(StrictModel):
    nights: int = Field(ge=1, le=MAX_NIGHTS)
    nightly_price: BookingAmount
    cleaning_fee: BookingAmount
    subtotal: BookingAmount
    service_fee: BookingAmount
    total: BookingAmount
    currency: Currency = "USD"


class _OrmResponse(StrictModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("*", mode="before")
    @classmethod
    def read_utc_datetime(cls, value: object) -> object:
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value


class ReservationSummary(_OrmResponse):
    reservation_id: UUID
    property_id: EntityId
    guest_id: EntityId
    host_id: EntityId | None
    check_in: StayDate
    check_out: StayDate
    guest_count: GuestCount
    booking_datetime: datetime
    status: ReservationStatus
    total: BookingAmount | None
    currency: Currency


class ReservationDetails(ReservationSummary):
    guest_message: str | None
    nightly_price: BookingAmount | None
    cleaning_fee: BookingAmount | None
    subtotal: BookingAmount | None
    service_fee: BookingAmount | None
    cancellation_reason: str | None
    cancelled_by: str | None
    trace_id: UUID
    created_at: datetime
    updated_at: datetime


class ReservationStatusHistory(_OrmResponse):
    id: int
    reservation_id: UUID
    previous_status: ReservationStatus | None
    new_status: ReservationStatus
    actor_id: str
    trace_id: UUID
    timestamp: datetime
    reason: str | None


ReservationList = Page[ReservationSummary]
