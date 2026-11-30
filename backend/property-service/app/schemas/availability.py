"""Availability read and update (API doc 7.4)."""
from datetime import date
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from shared.schemas import StrictModel


class AvailabilityIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"property_id": 2001, "start_date": "2026-12-01", "end_date": "2027-01-01"}]})
    property_id: int = Field(ge=1)
    start_date: date = Field(description="Window start, inclusive.")
    end_date: date = Field(description="Window end, exclusive; at most 365 days after start_date.")


class RangeOut(BaseModel):
    """Owner sees every field; other callers see start_date, end_date and status "unavailable" only."""
    availability_id: Optional[int] = Field(default=None, examples=[88])
    start_date: str = Field(examples=["2026-12-10"])
    end_date: str = Field(examples=["2026-12-12"])
    status: Literal["blocked", "held", "booked", "unavailable"]
    source: Optional[Literal["host", "booking"]] = None
    updated_datetime: Optional[str] = Field(default=None, examples=["2026-11-01T17:00:00Z"])


class AvailabilityOut(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "property_id": 2001, "start_date": "2026-12-01", "end_date": "2027-01-01", "availability_version": 7,
        "unavailable_ranges": [
            {"availability_id": 88, "start_date": "2026-12-10", "end_date": "2026-12-12", "status": "blocked",
             "source": "host", "updated_datetime": "2026-11-01T17:00:00Z"},
            {"availability_id": 91, "start_date": "2026-12-18", "end_date": "2026-12-20", "status": "held",
             "source": "booking", "updated_datetime": "2026-11-02T18:30:01Z"}]}]})
    property_id: int
    start_date: str
    end_date: str
    availability_version: int
    unavailable_ranges: list[RangeOut]


class BlockChange(StrictModel):
    action: Literal["block"]
    start_date: date = Field(description="Inclusive; today or later.")
    end_date: date = Field(description="Exclusive; after start_date.")
    note: Optional[str] = Field(default=None, max_length=200)


class UnblockChange(StrictModel):
    action: Literal["unblock"]
    availability_id: int = Field(ge=1)


Change = Annotated[Union[BlockChange, UnblockChange], Field(discriminator="action")]


class AvailabilityUpdateIn(StrictModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "property_id": 2001, "expected_version": 7,
        "changes": [{"action": "block", "start_date": "2026-12-24", "end_date": "2026-12-27", "note": "Family visit"},
                    {"action": "unblock", "availability_id": 88}]}]})
    property_id: int = Field(ge=1)
    expected_version: int = Field(ge=1, description="availability_version the host last read.")
    changes: list[Change] = Field(min_length=1, max_length=50)


class BlockOut(BaseModel):
    availability_id: int
    start_date: str
    end_date: str
    status: Literal["blocked"]
    source: Literal["host"]
    updated_datetime: str


class AvailabilityUpdateOut(BaseModel):
    property_id: int = Field(examples=[2001])
    availability_version: int = Field(examples=[8])
    updated_datetime: str = Field(examples=["2026-11-02T19:10:00Z"])
    blocks: list[BlockOut]
