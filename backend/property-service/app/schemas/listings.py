"""Request/response models for create, update, delete and byHost (API doc 7.1, 7.2)."""
import re
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.common import Amenity, PropertyType
from shared.schemas import Money, StrictModel

PRICE = Annotated[Money, Field(ge=Decimal("10.00"), le=Decimal("10000.00"), examples=["189.00"])]
FEE = Annotated[Money, Field(ge=Decimal("0.00"), le=Decimal("1000.00"), examples=["60.00"])]
POOL_KEY_RE = re.compile(r"^(apartment|house|condo|cabin|private_room|shared_room)_\d{2}\.jpg$")
MAX_PHOTOS = 10


class AddressIn(StrictModel):
    line1: str = Field(min_length=1, max_length=200, examples=["101 Market St"])
    city: str = Field(min_length=1, max_length=80, examples=["San Jose"])
    state: str = Field(pattern=r"^[A-Z]{2}$", examples=["CA"])
    postal_code: str = Field(min_length=3, max_length=10, pattern=r"^[A-Za-z0-9 -]+$", examples=["95113"])
    country: str = Field(default="USA", min_length=2, max_length=60, examples=["USA"])

    @field_validator("line1", "city", "country")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("must not be blank")
        return v


class LocationIn(StrictModel):
    lat: float = Field(ge=-90, le=90, examples=[37.3352])
    lng: float = Field(ge=-180, le=180, examples=[-121.893])


def _check_bathrooms(v: Optional[Decimal]) -> Optional[Decimal]:
    if v is not None and (v * 2) % 1 != 0:
        raise ValueError("bathrooms must be in 0.5 steps")
    return v


def _check_photos(v: Optional[list[str]]) -> Optional[list[str]]:
    if v is None:
        return v
    from app.config import settings
    from pathlib import Path

    if len(set(v)) != len(v):
        raise ValueError("photos must be unique")
    pool = Path(settings.media_pool_dir)
    for key in v:
        if not POOL_KEY_RE.match(key) or not (pool / key).is_file():
            raise ValueError(f"{key!r} is not a file in the photo pool")
    return v


def _unique(v):
    if v is not None and len(set(v)) != len(v):
        raise ValueError("values must be unique")
    return v


class CreatePropertyIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "title": "Sunny 2BR near Downtown San Jose", "description": "Quiet two-bedroom apartment ...",
        "property_type": "apartment",
        "address": {"line1": "101 Market St", "city": "San Jose", "state": "CA", "postal_code": "95113",
                    "country": "USA"},
        "location": {"lat": 37.3352, "lng": -121.893}, "capacity": 4, "bedrooms": 2, "bathrooms": 1.5,
        "amenities": ["wifi", "kitchen", "parking"], "nightly_price": "189.00", "cleaning_fee": "60.00",
        "currency": "USD", "status": "active", "photos": ["apartment_01.jpg", "apartment_04.jpg"]}]})

    title: str = Field(min_length=5, max_length=120)
    description: str = Field(min_length=1, max_length=5000)
    property_type: PropertyType
    address: AddressIn
    location: LocationIn
    capacity: int = Field(ge=1, le=16)
    bedrooms: int = Field(ge=0, le=20)
    bathrooms: Decimal = Field(ge=0, le=20, max_digits=3, decimal_places=1)
    amenities: list[Amenity] = Field(default_factory=list, max_length=12)
    nightly_price: PRICE
    cleaning_fee: FEE = Decimal("0.00")
    currency: Literal["USD"] = "USD"
    status: Literal["draft", "active"] = "active"
    photos: list[str] = Field(default_factory=list, max_length=MAX_PHOTOS,
                              description="Pool file names (e.g. apartment_03.jpg), shown in this order.")

    _bath = field_validator("bathrooms")(_check_bathrooms)
    _photos = field_validator("photos")(_check_photos)
    _amen = field_validator("amenities")(_unique)

    @field_validator("title", "description")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class CreatedOut(BaseModel):
    property_id: int = Field(examples=[2001])
    host_id: int = Field(examples=[501])
    status: Literal["draft", "active"]
    version: int = Field(examples=[1])
    created_datetime: str = Field(examples=["2026-11-02T18:30:00Z"])


NOT_EDITABLE = ("host_id", "rating", "review_count", "created_datetime")


class UpdatePropertyIn(StrictModel):
    """Only supplied fields change. amenities and photos replace the whole list; address replaces the whole object."""
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "property_id": 2001, "version": 3, "nightly_price": "175.00",
        "amenities": ["wifi", "kitchen", "parking", "workspace"]}]})

    property_id: int = Field(ge=1)
    version: int = Field(ge=1, description="Current version (optimistic locking).")
    title: Optional[str] = Field(default=None, min_length=5, max_length=120)
    description: Optional[str] = Field(default=None, min_length=1, max_length=5000)
    property_type: Optional[PropertyType] = None
    address: Optional[AddressIn] = None
    location: Optional[LocationIn] = None
    capacity: Optional[int] = Field(default=None, ge=1, le=16)
    bedrooms: Optional[int] = Field(default=None, ge=0, le=20)
    bathrooms: Optional[Decimal] = Field(default=None, ge=0, le=20, max_digits=3, decimal_places=1)
    amenities: Optional[list[Amenity]] = Field(default=None, max_length=12)
    nightly_price: Optional[PRICE] = None
    cleaning_fee: Optional[FEE] = None
    currency: Optional[Literal["USD"]] = None
    status: Optional[Literal["draft", "active", "inactive"]] = Field(
        default=None, description="`deleted` is set only by /properties/delete.")
    photos: Optional[list[str]] = Field(default=None, max_length=MAX_PHOTOS)
    # Accepted only so they can be rejected with 422 FIELD_NOT_EDITABLE (API doc 7.1).
    host_id: Optional[Any] = Field(default=None, json_schema_extra={"readOnly": True})
    rating: Optional[Any] = Field(default=None, json_schema_extra={"readOnly": True})
    review_count: Optional[Any] = Field(default=None, json_schema_extra={"readOnly": True})
    created_datetime: Optional[Any] = Field(default=None, json_schema_extra={"readOnly": True})

    _bath = field_validator("bathrooms")(_check_bathrooms)
    _photos = field_validator("photos")(_check_photos)
    _amen = field_validator("amenities")(_unique)

    @field_validator("title", "description")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class UpdatedOut(BaseModel):
    property_id: int = Field(examples=[2001])
    version: int = Field(examples=[4])
    updated_datetime: str = Field(examples=["2026-11-02T19:00:00Z"])


class PropertyIdIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"property_id": 2001}]})
    property_id: int = Field(ge=1)


class ByHostIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "q": "downtown", "status": ["active", "inactive"], "city": "San Jose", "page": 1, "page_size": 20}]})

    q: Optional[str] = Field(default=None, min_length=1, max_length=100,
                             description="Matched against title and description.")
    status: Optional[list[Literal["draft", "active", "inactive"]]] = Field(default=None, max_length=3)
    city: Optional[str] = Field(default=None, min_length=1, max_length=80)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)

    _st = field_validator("status")(_unique)

    @field_validator("q", "city")
    @classmethod
    def _strip(cls, v):
        if v is None:
            return v
        v = " ".join(v.split())
        if not v:
            raise ValueError("must not be blank")
        return v


class ByHostItem(BaseModel):
    property_id: int
    title: str
    status: Literal["draft", "active", "inactive"]
    nightly_price: str = Field(examples=["175.00"])
    rating: Optional[str] = Field(examples=["4.70"])
    review_count: int
    upcoming_booked_nights: int = Field(examples=[6])
    version: int


class ByHostOut(BaseModel):
    items: list[ByHostItem]
    page: int
    page_size: int
    total: int
    total_pages: int
