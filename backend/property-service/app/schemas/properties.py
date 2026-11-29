"""Request/response models for the listing endpoints (API doc 7.1)."""
from datetime import date
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import AddressOut, Amenity, LocationOut, PhotoOut, PropertyStatus, PropertyType
from shared.schemas import StrictModel


class GetPropertyIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"property_id": 2001, "check_in": "2026-12-18", "check_out": "2026-12-20"}]})

    property_id: int = Field(ge=1)
    check_in: Optional[date] = Field(default=None, description="YYYY-MM-DD, inclusive. Send with check_out.")
    check_out: Optional[date] = Field(default=None, description="YYYY-MM-DD, exclusive. Must be after check_in.")


class HostSummary(BaseModel):
    host_id: int = Field(examples=[501])
    name: Optional[str] = Field(default=None, examples=["Daniel Ortiz"],
                                description="null when user-service is unavailable")
    verification_status: Optional[str] = Field(default=None, examples=["verified"],
                                               description="null when user-service is unavailable")


class PriceEstimate(BaseModel):
    nights: int = Field(examples=[2])
    subtotal: str = Field(examples=["378.00"])
    cleaning_fee: str = Field(examples=["60.00"])
    total_before_fees: str = Field(examples=["438.00"])


class PropertyDetailOut(BaseModel):
    """available_for_dates and price_estimate are present only when both dates are supplied."""
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "property_id": 2001, "title": "Sunny 2BR near Downtown San Jose", "description": "Quiet two-bedroom apartment ...",
        "property_type": "apartment", "address": {"city": "San Jose", "state": "CA", "country": "USA"},
        "location": {"lat": 37.3352, "lng": -121.893}, "capacity": 4, "bedrooms": 2, "bathrooms": 1.5,
        "amenities": ["wifi", "kitchen", "parking"], "nightly_price": "189.00", "cleaning_fee": "60.00",
        "currency": "USD", "status": "active", "rating": "4.70", "review_count": 23, "version": 3,
        "created_datetime": "2026-11-02T18:30:00Z",
        "host": {"host_id": 501, "name": "Daniel Ortiz", "verification_status": "verified"},
        "is_saved": False, "available_for_dates": True,
        "price_estimate": {"nights": 2, "subtotal": "378.00", "cleaning_fee": "60.00", "total_before_fees": "438.00"},
        "photos": [{"position": 1, "url": "/media/properties/2001/1.jpg"}]}]})

    property_id: int
    title: str
    description: str
    property_type: PropertyType
    address: AddressOut
    location: LocationOut
    capacity: int
    bedrooms: int
    bathrooms: float
    amenities: list[Amenity]
    nightly_price: str
    cleaning_fee: str
    currency: str
    status: PropertyStatus
    rating: Optional[str]
    review_count: int
    version: int
    created_datetime: str
    host: HostSummary
    is_saved: bool
    available_for_dates: Optional[bool] = None
    price_estimate: Optional[PriceEstimate] = None
    photos: list[PhotoOut]
