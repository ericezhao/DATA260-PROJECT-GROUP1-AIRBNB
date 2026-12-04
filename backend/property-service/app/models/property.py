"""Entity models. Column definitions mirror database/mysql/03_properties.sql."""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    CHAR, DECIMAL, TIMESTAMP, Date, DateTime, Enum, ForeignKey, Index, Integer, SmallInteger, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.mysql import DATETIME, INTEGER, TINYINT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.database import Base

PROPERTY_TYPES = ("apartment", "house", "condo", "cabin", "private_room", "shared_room")
PROPERTY_STATUSES = ("draft", "active", "inactive", "deleted")
AMENITIES = ("wifi", "kitchen", "parking", "washer", "air_conditioning", "heating", "pool",
             "pet_friendly", "workspace", "tv", "hot_tub", "ev_charger")
BLOCK_STATUSES = ("blocked", "held", "booked")
BLOCK_SOURCES = ("host", "booking")

_UINT = INTEGER(unsigned=True).with_variant(Integer(), "sqlite")
_TINY = TINYINT(unsigned=True).with_variant(SmallInteger(), "sqlite")
_NOW6 = text("CURRENT_TIMESTAMP(6)")
_DT6 = DATETIME(fsp=6).with_variant(DateTime(), "sqlite")


class Property(Base):
    __tablename__ = "properties"
    __table_args__ = (
        Index("idx_city_status_price", "city", "status", "nightly_price"),
        Index("idx_host", "host_id", "status"),
        Index("ft_title_description", "title", "description", mysql_prefix="FULLTEXT"),
    )

    property_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host_id: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    property_type: Mapped[str] = mapped_column(Enum(*PROPERTY_TYPES, name="property_type"), nullable=False)
    address_line1: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    state: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    postal_code: Mapped[str] = mapped_column(String(10), nullable=False)
    country: Mapped[str] = mapped_column(String(60), nullable=False, server_default="USA")
    latitude: Mapped[Decimal] = mapped_column(DECIMAL(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(DECIMAL(9, 6), nullable=False)
    capacity: Mapped[int] = mapped_column(_TINY, nullable=False)
    bedrooms: Mapped[int] = mapped_column(_TINY, nullable=False)
    bathrooms: Mapped[Decimal] = mapped_column(DECIMAL(3, 1), nullable=False)
    nightly_price: Mapped[Decimal] = mapped_column(DECIMAL(10, 2), nullable=False)
    cleaning_fee: Mapped[Decimal] = mapped_column(DECIMAL(10, 2), nullable=False, server_default="0.00")
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False, server_default="USD")
    status: Mapped[str] = mapped_column(Enum(*PROPERTY_STATUSES, name="property_status"), nullable=False,
                                        server_default="active")
    rating: Mapped[Optional[Decimal]] = mapped_column(DECIMAL(3, 2), nullable=True)
    review_count: Mapped[int] = mapped_column(_UINT, nullable=False, server_default="0")
    version: Mapped[int] = mapped_column(_UINT, nullable=False, server_default="1")
    availability_version: Mapped[int] = mapped_column(_UINT, nullable=False, server_default="1")
    created_datetime: Mapped[datetime] = mapped_column(_DT6, nullable=False,
                                                       server_default=_NOW6)
    updated_datetime: Mapped[datetime] = mapped_column(_DT6, nullable=False,
                                                       server_default=_NOW6, server_onupdate=_NOW6)

    amenities: Mapped[list["PropertyAmenity"]] = relationship(
        back_populates="property", cascade="all, delete-orphan", passive_deletes=True,
        order_by="PropertyAmenity.amenity")
    photos: Mapped[list["PropertyPhoto"]] = relationship(
        back_populates="property", cascade="all, delete-orphan", passive_deletes=True,
        order_by="PropertyPhoto.position")
    availability_blocks: Mapped[list["AvailabilityBlock"]] = relationship(
        back_populates="property", cascade="all, delete-orphan", passive_deletes=True,
        order_by="AvailabilityBlock.start_date")


class PropertyAmenity(Base):
    __tablename__ = "property_amenities"
    __table_args__ = (Index("idx_amenity_property", "amenity", "property_id"),)

    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.property_id", ondelete="CASCADE"), primary_key=True)
    amenity: Mapped[str] = mapped_column(Enum(*AMENITIES, name="amenity"), primary_key=True)

    property: Mapped[Property] = relationship(back_populates="amenities")


class PropertyPhoto(Base):
    __tablename__ = "property_photos"
    __table_args__ = (UniqueConstraint("property_id", "position", name="uq_photos_property_position"),)

    photo_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.property_id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(_TINY, nullable=False)
    file_key: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str] = mapped_column(String(300), nullable=False)

    property: Mapped[Property] = relationship(back_populates="photos")


class AvailabilityBlock(Base):
    __tablename__ = "availability_blocks"
    __table_args__ = (
        UniqueConstraint("reservation_id", name="uq_blocks_reservation"),
        Index("idx_property_dates", "property_id", "start_date", "end_date"),
    )

    availability_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.property_id", ondelete="CASCADE"), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)   # inclusive
    end_date: Mapped[date] = mapped_column(Date, nullable=False)     # exclusive
    status: Mapped[str] = mapped_column(Enum(*BLOCK_STATUSES, name="block_status"), nullable=False)
    source: Mapped[str] = mapped_column(Enum(*BLOCK_SOURCES, name="block_source"), nullable=False)
    reservation_id: Mapped[Optional[str]] = mapped_column(CHAR(36), nullable=True)
    guest_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    updated_datetime: Mapped[datetime] = mapped_column(_DT6, nullable=False,
                                                       server_default=_NOW6, server_onupdate=_NOW6)

    property: Mapped[Property] = relationship(back_populates="availability_blocks")


class SavedProperty(Base):
    __tablename__ = "saved_properties"
    __table_args__ = (Index("idx_saved_property", "property_id"),)

    guest_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.property_id", ondelete="CASCADE"), primary_key=True)
    saved_at: Mapped[datetime] = mapped_column(_DT6, nullable=False, server_default=_NOW6)


class PropertyProcessedEvent(Base):
    __tablename__ = "property_processed_events"

    consumer_group: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())


RESERVATION_STATES = ("held", "booked", "released")


class PropertyReservationState(Base):
    """Furthest state reached by a reservation (out-of-order protection for booking events)."""
    __tablename__ = "property_reservation_states"
    __table_args__ = (Index("idx_reservation_states_property", "property_id"),)

    reservation_id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    property_id: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Enum(*RESERVATION_STATES, name="reservation_state"), nullable=False)
    last_event: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_datetime: Mapped[datetime] = mapped_column(_DT6, nullable=False, server_default=_NOW6,
                                                       server_onupdate=_NOW6)
