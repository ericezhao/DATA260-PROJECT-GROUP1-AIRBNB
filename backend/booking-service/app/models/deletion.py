"""Durable Booking fences for guest and property deletion."""

from datetime import datetime

from sqlalchemy import BigInteger, String
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from shared.database import Base


class DeletionFence(Base):
    __tablename__ = "booking_deletion_fences"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    entity_type: Mapped[str] = mapped_column(String(8), primary_key=True)
    entity_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    host_id: Mapped[int | None] = mapped_column(BigInteger)
