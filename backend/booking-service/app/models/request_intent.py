"""Minimal durable proof that Booking authenticated a request before Kafka send."""

from datetime import datetime

from sqlalchemy import BigInteger, CHAR, String, Index
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from shared.database import Base


class BookingRequestIntent(Base):
    __tablename__ = "booking_request_intents"
    __table_args__ = (
        Index("ix_booking_request_intents_property", "property_id"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    reservation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    property_id: Mapped[int] = mapped_column(BigInteger)
    host_id: Mapped[int | None] = mapped_column(BigInteger)
    request_digest: Mapped[str] = mapped_column(CHAR(64))
    trace_id: Mapped[str] = mapped_column(String(36))
    prepared_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6))
