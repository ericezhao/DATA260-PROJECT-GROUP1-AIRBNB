"""Saved properties (API doc 7.3)."""
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from shared.schemas import PageParams


class SavedOut(BaseModel):
    property_id: int = Field(examples=[2001])
    saved_at: str = Field(examples=["2026-11-02T18:45:00Z"])


class SavedListIn(PageParams):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"page": 1, "page_size": 20}]})


class SavedItem(BaseModel):
    property_id: int
    title: str
    city: str
    nightly_price: str = Field(examples=["175.00"])
    rating: Optional[str] = Field(examples=["4.70"])
    saved_at: str = Field(examples=["2026-11-02T18:45:00Z"])


class SavedPage(BaseModel):
    items: list[SavedItem]
    page: int
    page_size: int
    total: int
    total_pages: int
