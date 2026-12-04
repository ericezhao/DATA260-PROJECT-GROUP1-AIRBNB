from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import product
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.reservations import BookingPriceBreakdown, BookingRequest, ReservationLookup
from app.services.pricing import calculate_price, night_count, stay_nights
from app.services.status import (
    InvalidStatusTransition, ReservationStatus as Status, can_cancel, holds_nights,
    is_terminal, must_release_nights, validate_cancellation, validate_transition,
)

ALLOWED = {
    (None, Status.PROCESSING),
    (Status.PROCESSING, Status.PENDING_HOST),
    (Status.PROCESSING, Status.REJECTED),
    (Status.PROCESSING, Status.CANCELLED),
    (Status.PENDING_HOST, Status.APPROVED),
    (Status.PENDING_HOST, Status.DECLINED),
    (Status.PENDING_HOST, Status.EXPIRED),
    (Status.PENDING_HOST, Status.CANCELLED),
    (Status.APPROVED, Status.CANCELLED),
}
TERMINAL = {Status.DECLINED, Status.CANCELLED, Status.REJECTED, Status.EXPIRED}
CANCELLABLE = {Status.PENDING_HOST, Status.APPROVED}


@pytest.mark.parametrize(("previous", "target"), tuple(product([None, *Status], Status)))
def test_transitions(previous, target):
    if (previous, target) in ALLOWED:
        validate_transition(previous, target)
        assert must_release_nights(previous, target) == (previous in CANCELLABLE and target in TERMINAL)
    else:
        with pytest.raises(InvalidStatusTransition):
            validate_transition(previous, target)
        with pytest.raises(InvalidStatusTransition):
            must_release_nights(previous, target)


@pytest.mark.parametrize("status", Status)
def test_status_policies(status):
    assert is_terminal(status) == (status in TERMINAL)
    assert can_cancel(status) == holds_nights(status) == (status in CANCELLABLE)
    if status in CANCELLABLE:
        validate_cancellation(status)
    else:
        with pytest.raises(InvalidStatusTransition):
            validate_cancellation(status)


@pytest.fixture
def booking():
    today = datetime.now(timezone.utc).date()
    return {
        "property_id": 1, "check_in": today.isoformat(),
        "check_out": (today + timedelta(days=2)).isoformat(), "guest_count": 1,
    }


def test_valid_request_and_stay_boundaries(booking):
    request = BookingRequest.model_validate(booking)
    assert request.model_dump(mode="json") == {**booking, "guest_message": None}
    assert night_count(request.check_in, request.check_out) == 2
    assert stay_nights(request.check_in, request.check_out) == (
        request.check_in, request.check_in + timedelta(days=1),
    )
    assert night_count(request.check_in, request.check_in + timedelta(days=30)) == 30


@pytest.mark.parametrize("changes", [
    {"check_in": "2100-02-30"}, {"check_in": "2000-01-01"}, {"check_out": 2000000000},
    {"check_out": "2000-01-01"}, {"check_out": "2100-01-01"}, {"guest_count": 0},
    {"guest_count": 1.5}, {"guest_count": True}, {"guest_message": "a" * 1001}, {"guest_id": 1},
    {"check_in": "2099-01-01T00:00:00"},
])
def test_invalid_request(booking, changes):
    with pytest.raises(ValidationError):
        BookingRequest.model_validate({**booking, **changes})


@pytest.mark.parametrize("days", [-1, 0, 31])
def test_invalid_stay_length(booking, days):
    check_in = datetime.fromisoformat(booking["check_in"]).date()
    check_out = check_in + timedelta(days=days)
    with pytest.raises(ValidationError):
        BookingRequest.model_validate({**booking, "check_out": check_out.isoformat()})
    with pytest.raises(ValueError):
        night_count(check_in, check_out)


def test_reservation_uuid():
    identifier = uuid4()
    assert ReservationLookup(reservation_id=str(identifier)).reservation_id == identifier
    with pytest.raises(ValidationError):
        ReservationLookup(reservation_id="123")


@pytest.mark.parametrize(
    ("days", "rate", "cleaning", "subtotal", "service", "total"),
    [(1, "99.95", "0.00", "99.95", "10.00", "109.95"),
     (3, "12.35", "1.23", "37.05", "3.71", "41.99"),
     (2, "0.10", "0.20", "0.20", "0.02", "0.42")],
)
def test_exact_pricing(booking, days, rate, cleaning, subtotal, service, total):
    check_in = datetime.fromisoformat(booking["check_in"]).date()
    price = calculate_price(check_in, check_in + timedelta(days=days), Decimal(rate), Decimal(cleaning))
    assert price["total"] == Decimal(total)
    assert BookingPriceBreakdown.model_validate(price).model_dump() == {
        "nights": days, "nightly_price": rate, "cleaning_fee": cleaning, "subtotal": subtotal,
        "service_fee": service, "total": total, "currency": "USD",
    }


@pytest.mark.parametrize("amount", ["NaN", "-1.00", "100000000.00", "1.555", "1e2", 0.1, Decimal("NaN")])
def test_invalid_money(amount):
    with pytest.raises(ValidationError):
        BookingPriceBreakdown(
            nights=1, nightly_price=amount, cleaning_fee="0.00", subtotal="0.10",
            service_fee="0.01", total="0.11",
        )
