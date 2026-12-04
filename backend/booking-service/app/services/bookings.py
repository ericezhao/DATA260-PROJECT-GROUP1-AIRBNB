"""Booking use cases and transaction boundaries."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import Request
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import repository as repo
from app.database.connection import get_request_intent_session_factory
from app.kafka.topics import BOOKING_WORKER_GROUP
from app.models.reservations import Reservation, utc_now
from app.schemas.booking_api import (
    AcceptedBooking, ApprovedBooking, BookingDetails, CancelledBooking, DeclinedBooking,
    GuestFilter, GuestItem, HistoryItem, ProcessingBooking, PropertyFilter, PropertyItem, PropertySummary,
)
from app.schemas.reservations import BookingPriceBreakdown, BookingRequestBody, ReservationDetails
from app.services.booking_events import BookingPublisher
from app.services.deletion import deleted_property_owner, guest_is_deleted, lock_request_fences
from app.services.pricing import night_count
from app.services.request_intents import prepare_request
from app.services.property_client import PropertyClient, PropertyRecord
from app.services.status import (
    InvalidStatusTransition, ReservationStatus as Status, validate_cancellation, validate_transition,
)
from shared.auth import CurrentUser
from shared.errors import AppError
from shared.errors.errors import get_trace_id
from shared.kafka.envelope import new_event
from shared.kafka.topics import BOOKING_REQUESTED
from shared.responses import ok
from shared.schemas import make_page


def _today():
    return datetime.now(timezone.utc).date()


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc)


def _actor_number(user: CurrentUser) -> int:
    if not user.user_id.isascii() or not user.user_id.isdecimal() or len(user.user_id) > 19:
        raise AppError(401, "UNAUTHORIZED", "Invalid Booking identity.")
    identifier = int(user.user_id)
    if not 0 < identifier < 2**63 or str(identifier) != user.user_id:
        raise AppError(401, "UNAUTHORIZED", "Invalid Booking identity.")
    return identifier


@dataclass
class BookingService:
    sessions: sessionmaker
    properties: PropertyClient
    publisher: BookingPublisher
    request: Request
    user: CurrentUser

    def __post_init__(self) -> None:
        self.actor_number = _actor_number(self.user)
        self.trace_id = get_trace_id(self.request)

    def _property(self, property_id: int, **dates) -> PropertyRecord | None:
        return self.properties.get(
            property_id, bearer=self.request.headers["Authorization"], trace_id=self.trace_id, **dates,
        )

    def _host_owns(self, property_id: int, *, forbidden_code: str, missing_is_not_found: bool = False) -> PropertyRecord:
        prop = self._property(property_id)
        if prop is None and missing_is_not_found:
            raise AppError(404, "PROPERTY_NOT_FOUND", "Property not found.")
        if prop is None or prop.host_id != self.actor_number:
            raise AppError(403, forbidden_code, "The caller does not own this property.")
        return prop

    def _party(self, guest_id: int, host_id: int | None, property_id: int) -> PropertyRecord | None:
        if self.user.role == "guest" and guest_id == self.actor_number:
            return None
        if self.user.role == "host" and (host_id is None or host_id == self.actor_number):
            return self._host_owns(
                property_id, forbidden_code="NOT_RESERVATION_PARTY",
            )
        raise AppError(403, "NOT_RESERVATION_PARTY", "The caller is not a reservation party.")

    def _title(self, property_id: int) -> str | None:
        try:
            prop = self._property(property_id)
        except AppError as exc:
            if exc.code != "PROPERTY_SERVICE_UNAVAILABLE":
                raise
            return None
        return prop.title if prop else None

    def _trace_uuid(self) -> UUID:
        try:
            return UUID(self.trace_id)
        except ValueError:
            raise AppError(422, "VALIDATION_ERROR", "X-Trace-ID must be a UUID.") from None

    def _write(self, key: UUID, operation: str, body: BaseModel, action):
        canonical = json.dumps(
            {"operation": operation, "body": body.model_dump(mode="json")}, sort_keys=True, separators=(",", ":"),
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        with self.sessions.begin() as session:
            record = repo.claim_http_key(session, str(key), self.user.actor_id, digest)
            if record.actor_id != self.user.actor_id or record.request_hash != digest:
                raise AppError(409, "IDEMPOTENCY_KEY_REUSED", "This idempotency key belongs to a different request.")
            if record.http_status == 0:
                status, data, processing = action(session)
                response = ok(data, self.request)
                stored = {**response, "processing": processing.model_dump(mode="json")} if processing else response
                repo.complete_http_key(record, status, stored)
            return record.http_status, {field: record.response_body[field] for field in ("data", "meta")}

    def _event(
        self, session: Session, topic: str, reservation_id: UUID, property_id: int,
        payload: dict, *, trace_id: UUID,
    ) -> None:
        event = new_event(
            topic, source_service=settings.service_name, actor_id=self.user.actor_id, entity_type="reservation",
            entity_id=str(reservation_id), trace_id=str(trace_id), payload=payload,
        )
        self.publisher.accept(session, event, property_id=property_id)

    def request_booking(self, key: UUID, body: BookingRequestBody):
        def accept(session: Session):
            identity = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
            reservation_id = uuid5(NAMESPACE_URL, f"data260:booking:{key}:{self.user.actor_id}:{identity}")
            completed = repo.get_reservation(session, reservation_id)
            if (
                completed is not None and completed.guest_id == self.actor_number
                and completed.property_id == body.property_id and repo.already_processed(
                    session, BOOKING_WORKER_GROUP, f"{BOOKING_REQUESTED}:{reservation_id}",
                )
            ):
                # The committed worker result proves an earlier Kafka acceptance.
                return 202, AcceptedBooking(reservation_id=reservation_id, trace_id=completed.trace_id), None

            guest_fence, property_fence = lock_request_fences(session, self.actor_number, body.property_id)
            if guest_fence.deleted_at is not None:
                raise AppError(403, "GUEST_ACCOUNT_DELETED", "The guest account was deleted.")
            if property_fence.deleted_at is not None:
                raise AppError(404, "PROPERTY_NOT_FOUND", "Active property not found.")

            try:
                if body.check_in < _today():
                    raise ValueError("check_in must be today or later")
                night_count(body.check_in, body.check_out)
            except ValueError as exc:
                raise AppError(422, "INVALID_DATE_RANGE", str(exc)) from exc
            prop = self._property(body.property_id, check_in=body.check_in, check_out=body.check_out)
            if prop is None or prop.status != "active":
                raise AppError(404, "PROPERTY_NOT_FOUND", "Active property not found.")
            if body.guest_count > prop.capacity:
                raise AppError(422, "CAPACITY_EXCEEDED", "Guest count exceeds property capacity.")

            event = prepare_request(get_request_intent_session_factory(), new_event(
                BOOKING_REQUESTED, source_service=settings.service_name,
                actor_id=self.user.actor_id, entity_type="reservation", entity_id=str(reservation_id),
                trace_id=str(self._trace_uuid()), payload={
                    **body.model_dump(mode="json"), "reservation_id": str(reservation_id), "guest_id": self.actor_number,
                },
            ), host_id=prop.host_id)
            trace_id = UUID(event.trace_id)
            processing = ProcessingBooking(
                reservation_id=reservation_id, property=PropertySummary(property_id=prop.property_id, title=prop.title),
                guest_id=self.actor_number, host_id=prop.host_id, check_in=body.check_in, check_out=body.check_out,
                guest_count=body.guest_count, guest_message=body.guest_message,
                booking_datetime=event.timestamp, trace_id=trace_id, actor_id=self.user.actor_id,
            )
            self.publisher.accept(session, event, property_id=prop.property_id)
            return 202, AcceptedBooking(reservation_id=reservation_id, trace_id=trace_id), processing

        return self._write(key, "request", body, accept)

    def get_booking(self, reservation_id: UUID) -> BookingDetails:
        with self.sessions() as session:
            row = repo.get_reservation(session, reservation_id)
            if row is None:
                pending_data = repo.get_processing_request(session, reservation_id)
                if pending_data is None:
                    raise AppError(404, "RESERVATION_NOT_FOUND", "Reservation not found.")
                pending = ProcessingBooking.model_validate(pending_data)
                self._party(pending.guest_id, pending.host_id, pending.property.property_id)
                return BookingDetails(
                    **pending.model_dump(exclude={"actor_id"}), status=Status.PROCESSING, price_breakdown=None,
                    cancellation_reason=None, cancelled_by=None, status_history=[
                        HistoryItem(status=Status.PROCESSING, at=pending.booking_datetime, actor_id=pending.actor_id),
                    ],
                )

            former_owner = (
                self.user.role == "host" and self.actor_number == row.host_id
                and deleted_property_owner(session, row.property_id) == self.actor_number
            )
            prop = None if former_owner else self._party(row.guest_id, row.host_id, row.property_id)
            title = prop.title if prop else self._title(row.property_id)
            details = ReservationDetails.model_validate(row)
            if guest_is_deleted(session, row.guest_id):
                details.guest_message = None
            price = None
            if details.total is not None:
                price = BookingPriceBreakdown(
                    nights=night_count(row.check_in, row.check_out), **details.model_dump(include={
                        "nightly_price", "subtotal", "cleaning_fee", "service_fee", "total", "currency",
                    }),
                )
            history = [
                HistoryItem(status=entry.new_status, at=_utc(entry.timestamp), actor_id=entry.actor_id)
                for entry in repo.list_status_history(session, reservation_id)
            ]
            return BookingDetails(
                **details.model_dump(exclude={
                    "property_id", "nightly_price", "subtotal", "cleaning_fee", "service_fee", "total",
                    "currency", "created_at", "updated_at",
                }),
                property=PropertySummary(property_id=row.property_id, title=title),
                price_breakdown=price, status_history=history,
            )

    def by_property(self, body: PropertyFilter):
        with self.sessions() as session:
            former_owner = deleted_property_owner(session, body.property_id)
            if former_owner is None:
                self._host_owns(body.property_id, forbidden_code="NOT_PROPERTY_HOST", missing_is_not_found=True)
            elif former_owner != self.actor_number:
                raise AppError(403, "NOT_PROPERTY_HOST", "The caller does not own this property.")
            rows, total = repo.list_property_reservations(
                session, body.property_id, host_id=self.actor_number, statuses=body.status, date_from=body.date_from,
                date_to=body.date_to, page=body.page, page_size=body.page_size, by_check_in=True,
            )
            items = [PropertyItem(
                reservation_id=row.reservation_id, guest_id=row.guest_id, check_in=row.check_in, check_out=row.check_out,
                guest_count=row.guest_count, status=row.status, total=row.total, booking_datetime=_utc(row.booking_datetime),
            ) for row in rows]
        return make_page(items, body.page, body.page_size, total)

    def by_guest(self, body: GuestFilter):
        with self.sessions() as session:
            rows, total = repo.page_guest_bookings(
                session, self.actor_number, scope=body.scope, page=body.page, page_size=body.page_size, today=_today(),
            )
        titles = {}
        items = []
        for row in rows:
            if isinstance(row, Reservation):
                if row.property_id not in titles:
                    titles[row.property_id] = self._title(row.property_id)
                items.append(GuestItem(
                    reservation_id=row.reservation_id, property=PropertySummary(
                        property_id=row.property_id, title=titles[row.property_id],
                    ), check_in=row.check_in, check_out=row.check_out, status=row.status, total=row.total,
                ))
            else:
                pending = ProcessingBooking.model_validate(row)
                items.append(GuestItem(
                    reservation_id=pending.reservation_id, property=pending.property, check_in=pending.check_in,
                    check_out=pending.check_out, status=Status.PROCESSING, total=None,
                ))
        return make_page(items, body.page, body.page_size, total)

    def _authorize_change(self, target: Status, guest_id: int, host_id: int | None, property_id: int) -> None:
        if target == Status.CANCELLED:
            self._party(guest_id, host_id, property_id)
            return
        if host_id is not None and host_id != self.actor_number:
            raise AppError(403, "NOT_PROPERTY_HOST", "The caller does not own this reservation's property.")
        self._host_owns(property_id, forbidden_code="NOT_PROPERTY_HOST")

    def change_status(self, key: UUID, body: BaseModel, target: Status, *, reason: str | None = None):
        def change(session: Session):
            observed = repo.get_reservation(session, body.reservation_id)
            if observed is None:
                accepted = repo.get_processing_request(session, body.reservation_id)
                if accepted is None:
                    raise AppError(404, "RESERVATION_NOT_FOUND", "Reservation not found.")
                pending = ProcessingBooking.model_validate(accepted)
                self._authorize_change(target, pending.guest_id, pending.host_id, pending.property.property_id)
                raise AppError(409, "INVALID_STATUS_TRANSITION", "Reservation cannot transition to the requested status.")

            observed_status = observed.status
            row = repo.get_reservation(session, body.reservation_id, for_update=True)
            if row is None:
                raise AppError(404, "RESERVATION_NOT_FOUND", "Reservation not found.")
            self._authorize_change(target, row.guest_id, row.host_id, row.property_id)
            if row.status != observed_status:
                raise AppError(409, "INVALID_STATUS_TRANSITION", "The reservation changed. Refresh before trying again.")
            previous = row.status
            try:
                if target == Status.CANCELLED:
                    validate_cancellation(previous)
                else:
                    validate_transition(previous, target)
            except InvalidStatusTransition as exc:
                raise AppError(409, "INVALID_STATUS_TRANSITION", "Reservation cannot transition to the requested status.") from exc
            if target in {Status.APPROVED, Status.DECLINED} and repo.host_deadline_due(
                session, row.reservation_id, utc_now(),
            ):
                raise AppError(409, "INVALID_STATUS_TRANSITION", "The host approval window has expired.")
            if target == Status.CANCELLED:
                if row.check_in <= _today():
                    raise AppError(409, "CANCELLATION_WINDOW_CLOSED", "Check-in must be in the future.")
                if self.user.role == "host" and reason is None:
                    raise AppError(422, "VALIDATION_ERROR", "Hosts must provide a cancellation reason.",
                                   {"cancellation_reason": "Required for hosts."})

            row = repo.change_reservation_status(
                session, body.reservation_id, target, actor_id=self.user.actor_id, trace_id=UUID(row.trace_id), reason=reason,
            )
            session.flush()
            identifier = body.reservation_id
            updated = _utc(row.updated_at)
            payload = {
                "reservation_id": str(identifier), "property_id": row.property_id, "guest_id": row.guest_id,
                "host_id": row.host_id, "check_in": row.check_in.isoformat(), "check_out": row.check_out.isoformat(),
            }
            if target == Status.CANCELLED:
                payload.update(cancelled_by=row.cancelled_by, cancellation_reason=reason, previous_status=previous.value)
                data = CancelledBooking(reservation_id=identifier, updated_datetime=updated, cancelled_by=row.cancelled_by)
            elif target == Status.DECLINED:
                payload["reason"] = reason
                data = DeclinedBooking(reservation_id=identifier, updated_datetime=updated)
            else:
                data = ApprovedBooking(reservation_id=identifier, updated_datetime=updated)
            self._event(
                session, f"booking.{target.value}", identifier, row.property_id, payload, trace_id=UUID(row.trace_id),
            )
            return 200, data, None

        return self._write(key, target.value, body, change)
