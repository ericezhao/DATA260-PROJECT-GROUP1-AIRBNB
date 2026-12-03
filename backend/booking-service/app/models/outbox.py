"""Durable queue for Booking events caused by a MySQL state change."""

from datetime import datetime

from sqlalchemy import BigInteger, Index, JSON, String, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.models.reservations import utc_now
from shared.database import Base


class BookingOutbox(Base):
    __tablename__ = "booking_outbox"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_booking_outbox_event"),
        Index("ix_booking_outbox_ready", "published_at", "next_attempt_at", "id"),
        Index("ix_booking_outbox_property", "property_id", "published_at", "id"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    property_id: Mapped[int] = mapped_column(BigInteger)
    event_key: Mapped[str] = mapped_column(String(256, collation="utf8mb4_0900_bin"))
    envelope: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    next_attempt_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    published_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    last_error: Mapped[str | None] = mapped_column(String(500))
