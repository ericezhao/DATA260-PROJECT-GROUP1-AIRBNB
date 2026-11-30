"""Booking-owned tables in the shared MySQL database."""

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    BigInteger, CheckConstraint, Date, Enum, ForeignKey, Index, Integer, JSON, Numeric,
    String, Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.mysql import DATETIME, TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.services.status import ReservationStatus
from shared.database import Base

_TABLE_OPTIONS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
_KEY_COLLATION = "utf8mb4_0900_bin"


def utc_now() -> datetime:
    """MySQL DATETIME stores UTC without an offset."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _status_type():
    return Enum(
        ReservationStatus, values_callable=lambda statuses: [status.value for status in statuses],
        validate_strings=True,
    )


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (
        CheckConstraint("DATEDIFF(check_out, check_in) BETWEEN 1 AND 30", name="ck_reservation_stay"),
        CheckConstraint("guest_count >= 1", name="ck_reservation_guest_count"),
        CheckConstraint("currency = 'USD'", name="ck_reservation_currency"),
        _TABLE_OPTIONS,
    )

    reservation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    property_id: Mapped[int] = mapped_column(BigInteger, index=True)
    guest_id: Mapped[int] = mapped_column(BigInteger, index=True)
    host_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    check_in: Mapped[date] = mapped_column(Date, index=True)
    check_out: Mapped[date] = mapped_column(Date, index=True)
    guest_count: Mapped[int]
    guest_message: Mapped[str | None] = mapped_column(String(1000))
    booking_datetime: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    status: Mapped[ReservationStatus] = mapped_column(_status_type(), index=True)
    nightly_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    cleaning_fee: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    service_fee: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    total: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")
    cancellation_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_by: Mapped[str | None] = mapped_column(String(128))
    trace_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now, onupdate=utc_now)


class ReservationNight(Base):
    __tablename__ = "reservation_nights"
    __table_args__ = (
        UniqueConstraint("property_id", "night_date", name="uq_reservation_nights_property_date"),
        _TABLE_OPTIONS,
    )

    reservation_id: Mapped[str] = mapped_column(
        ForeignKey("reservations.reservation_id"), primary_key=True,
    )
    night_date: Mapped[date] = mapped_column(Date, primary_key=True)
    property_id: Mapped[int] = mapped_column(BigInteger)


class StatusHistory(Base):
    __tablename__ = "reservation_status_history"
    __table_args__ = (Index("ix_status_history_reservation_timestamp", "reservation_id", "timestamp"), _TABLE_OPTIONS)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservations.reservation_id"))
    previous_status: Mapped[ReservationStatus | None] = mapped_column(_status_type())
    new_status: Mapped[ReservationStatus] = mapped_column(_status_type())
    actor_id: Mapped[str] = mapped_column(String(128))
    trace_id: Mapped[str] = mapped_column(String(36))
    timestamp: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    reason: Mapped[str | None] = mapped_column(Text)


class PropertyLock(Base):
    __tablename__ = "property_locks"
    __table_args__ = _TABLE_OPTIONS

    property_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = _TABLE_OPTIONS

    idempotency_key: Mapped[str] = mapped_column(String(256, collation=_KEY_COLLATION), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    http_status: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), index=True)


class ProcessedEvent(Base):
    __tablename__ = "booking_processed_events"
    __table_args__ = _TABLE_OPTIONS

    consumer_group: Mapped[str] = mapped_column(String(64, collation=_KEY_COLLATION), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(256, collation=_KEY_COLLATION), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=text("CURRENT_TIMESTAMP"))
