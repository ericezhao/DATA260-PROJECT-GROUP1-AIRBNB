"""Canonical reservation lifecycle and nightly hold policy."""

from enum import StrEnum


class ReservationStatus(StrEnum):
    PROCESSING = "processing"
    PENDING_HOST = "pending_host"
    APPROVED = "approved"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


_TRANSITIONS = {
    None: frozenset({ReservationStatus.PROCESSING}),
    ReservationStatus.PROCESSING: frozenset({
        ReservationStatus.PENDING_HOST, ReservationStatus.REJECTED, ReservationStatus.CANCELLED,
    }),
    ReservationStatus.PENDING_HOST: frozenset({
        ReservationStatus.APPROVED, ReservationStatus.DECLINED,
        ReservationStatus.EXPIRED, ReservationStatus.CANCELLED,
    }),
    ReservationStatus.APPROVED: frozenset({ReservationStatus.CANCELLED}),
}
_HOLDING_STATUSES = frozenset({ReservationStatus.PENDING_HOST, ReservationStatus.APPROVED})


class InvalidStatusTransition(ValueError):
    """The requested reservation state change is outside the lifecycle."""


def validate_transition(previous: ReservationStatus | None, target: ReservationStatus) -> None:
    if target not in _TRANSITIONS.get(previous, ()):
        raise InvalidStatusTransition(f"Invalid reservation transition: {previous} -> {target}")


def is_terminal(status: ReservationStatus) -> bool:
    return ReservationStatus(status) not in _TRANSITIONS


def can_cancel(status: ReservationStatus) -> bool:
    return status in _HOLDING_STATUSES


def validate_cancellation(status: ReservationStatus) -> None:
    if not can_cancel(status):
        raise InvalidStatusTransition(f"Invalid manual cancellation from {status}")


def holds_nights(status: ReservationStatus) -> bool:
    return status in _HOLDING_STATUSES


def must_release_nights(previous: ReservationStatus | None, target: ReservationStatus) -> bool:
    validate_transition(previous, target)
    return previous in _HOLDING_STATUSES and not holds_nights(target)
