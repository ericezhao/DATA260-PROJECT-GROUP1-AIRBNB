"""Database models for the Property & Search Service (SQLAlchemy 2.0, shared.database.Base).

Tables are created by database/mysql/03_properties.sql; these classes mirror it.
"""
from app.models.property import (
    AMENITIES, BLOCK_SOURCES, BLOCK_STATUSES, PROPERTY_STATUSES, PROPERTY_TYPES, AvailabilityBlock, Property,
    PropertyAmenity, PropertyPhoto, PropertyProcessedEvent, PropertyReservationState, RESERVATION_STATES, SavedProperty,
)

__all__ = [
    "Property", "PropertyReservationState", "RESERVATION_STATES", "PropertyAmenity", "PropertyPhoto", "AvailabilityBlock", "SavedProperty", "PropertyProcessedEvent",
    "PROPERTY_TYPES", "PROPERTY_STATUSES", "AMENITIES", "BLOCK_STATUSES", "BLOCK_SOURCES",
]
