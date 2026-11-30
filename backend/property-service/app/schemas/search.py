"""Request/response models for /properties/search (API doc 7.2 plus the agreed `q` keyword)."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.common import Amenity, PropertyType
from shared.schemas import Money, StrictModel

SortKey = Literal["relevance", "price_asc", "price_desc", "rating"]
Strategy = Literal["indexed", "fulltext", "cached"]
NonNegativeMoney = Annotated[Money, Field(ge=0)]


class SearchIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "location": "San Jose", "check_in": "2026-12-18", "check_out": "2026-12-20", "guests": 2,
        "price_min": "50.00", "price_max": "250.00", "property_types": ["apartment", "condo"],
        "amenities": ["parking", "kitchen"], "min_rating": 4.5, "sort": "relevance", "page": 1, "page_size": 20,
        "search_strategy": "cached"}]})

    location: Optional[str] = Field(default=None, min_length=1, max_length=80,
                                    description="City, matched case-insensitively.")
    q: Optional[str] = Field(default=None, min_length=1, max_length=100,
                             description="Keyword matched against title and description (team addition).")
    check_in: Optional[date] = None
    check_out: Optional[date] = None
    guests: Optional[int] = Field(default=None, ge=1, le=16)
    price_min: Optional[NonNegativeMoney] = None
    price_max: Optional[NonNegativeMoney] = None
    property_types: Optional[list[PropertyType]] = Field(default=None, max_length=6)
    amenities: Optional[list[Amenity]] = Field(default=None, max_length=12)
    min_rating: Optional[Decimal] = Field(default=None, ge=0, le=5, max_digits=3, decimal_places=2)
    sort: SortKey = "relevance"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
    search_strategy: Strategy = "cached"

    @field_validator("location", "q")
    @classmethod
    def _strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = " ".join(v.split())
        if not v:
            raise ValueError("must not be blank")
        return v

    @field_validator("property_types", "amenities")
    @classmethod
    def _unique(cls, v):
        if v is not None and len(set(v)) != len(v):
            raise ValueError("values must be unique")
        return v


class SearchItem(BaseModel):
    property_id: int
    title: str
    property_type: PropertyType
    city: str
    capacity: int
    bedrooms: int
    nightly_price: str = Field(examples=["175.00"])
    currency: str = Field(examples=["USD"])
    rating: Optional[str] = Field(examples=["4.70"])
    review_count: int
    amenities: list[Amenity]
    thumbnail_url: Optional[str] = Field(examples=["/media/properties/2001/1.jpg"])
    total_before_fees: Optional[str] = Field(default=None, examples=["410.00"],
                                             description="Only when check_in and check_out are supplied.")


class SearchMeta(BaseModel):
    strategy: Strategy
    cache: Literal["HIT", "MISS", "BYPASS"]
    query_ms: int


class SearchOut(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "items": [{"property_id": 2001, "title": "Sunny 2BR near Downtown San Jose", "property_type": "apartment",
                   "city": "San Jose", "capacity": 4, "bedrooms": 2, "nightly_price": "175.00", "currency": "USD",
                   "rating": "4.70", "review_count": 23, "amenities": ["wifi", "kitchen", "parking", "workspace"],
                   "thumbnail_url": "/media/properties/2001/1.jpg", "total_before_fees": "410.00"}],
        "page": 1, "page_size": 20, "total": 1, "total_pages": 1,
        "search_meta": {"strategy": "cached", "cache": "HIT", "query_ms": 4}}]})

    items: list[SearchItem]
    page: int
    page_size: int
    total: int
    total_pages: int
    search_meta: SearchMeta
