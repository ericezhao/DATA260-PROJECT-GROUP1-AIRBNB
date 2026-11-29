"""Stay boundaries and exact USD booking calculations."""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

MAX_NIGHTS = 30
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("99999999.99")
SERVICE_RATE = Decimal("0.10")


def night_count(check_in: date, check_out: date) -> int:
    nights = (check_out - check_in).days
    if nights <= 0:
        raise ValueError("check_out must be after check_in")
    if nights > MAX_NIGHTS:
        raise ValueError(f"Stay must be at most {MAX_NIGHTS} nights")
    return nights


def stay_nights(check_in: date, check_out: date) -> tuple[date, ...]:
    return tuple(check_in + timedelta(days=i) for i in range(night_count(check_in, check_out)))


def _usd(amount: Decimal) -> Decimal:
    if not isinstance(amount, Decimal) or not amount.is_finite() or not 0 <= amount <= MAX_AMOUNT:
        raise ValueError("Amount must be a nonnegative Decimal within the USD storage range")
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def calculate_price(
    check_in: date, check_out: date, nightly_price: Decimal, cleaning_fee: Decimal,
) -> dict[str, Decimal | int | str]:
    nights = night_count(check_in, check_out)
    nightly_price = _usd(nightly_price)
    cleaning_fee = _usd(cleaning_fee)
    subtotal = _usd(nightly_price * nights)
    service_fee = _usd(subtotal * SERVICE_RATE)
    return {
        "nights": nights,
        "nightly_price": nightly_price,
        "cleaning_fee": cleaning_fee,
        "subtotal": subtotal,
        "service_fee": service_fee,
        "total": _usd(subtotal + cleaning_fee + service_fee),
        "currency": "USD",
    }
