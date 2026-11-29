"""Enums and small shapes shared by the property schemas (API doc section 4)."""
from typing import Literal, Optional

from pydantic import BaseModel, Field

PropertyType = Literal["apartment", "house", "condo", "cabin", "private_room", "shared_room"]
PropertyStatus = Literal["draft", "active", "inactive", "deleted"]
Amenity = Literal["wifi", "kitchen", "parking", "washer", "air_conditioning", "heating", "pool",
                  "pet_friendly", "workspace", "tv", "hot_tub", "ev_charger"]


class AddressOut(BaseModel):
    """line1 and postal_code only for the owner and guests with an approved reservation."""
    line1: Optional[str] = Field(default=None, examples=["101 Market St"])
    city: str = Field(examples=["San Jose"])
    state: str = Field(examples=["CA"])
    postal_code: Optional[str] = Field(default=None, examples=["95113"])
    country: str = Field(examples=["USA"])


class LocationOut(BaseModel):
    lat: float = Field(examples=[37.3352])
    lng: float = Field(examples=[-121.893])


class PhotoOut(BaseModel):
    position: int = Field(ge=1, examples=[1])
    url: str = Field(examples=["/media/properties/2001/1.jpg"])
