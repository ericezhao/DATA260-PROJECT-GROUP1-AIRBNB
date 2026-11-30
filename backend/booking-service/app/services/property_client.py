"""Direct, authenticated Property Service access."""

from typing import Annotated, Literal, Protocol

import httpx
from pydantic import AliasPath, BaseModel, Field, StrictBool, ValidationError

from app.config import settings
from app.schemas.reservations import BookingAmount, Currency, EntityId, StayDate
from shared.errors import AppError


class PropertyRecord(BaseModel):
    property_id: EntityId
    host_id: EntityId = Field(validation_alias=AliasPath("host", "host_id"))
    title: str
    capacity: Annotated[int, Field(strict=True, ge=1)]
    status: Literal["draft", "active", "inactive", "deleted"]
    nightly_price: BookingAmount
    cleaning_fee: BookingAmount
    currency: Currency
    available_for_dates: StrictBool | None = None


class PropertyClient(Protocol):
    def get(
        self, property_id: int, *, bearer: str, trace_id: str,
        check_in: StayDate | None = None, check_out: StayDate | None = None,
    ) -> PropertyRecord | None: ...


class HttpPropertyClient:
    def __init__(self, base_url: str):
        self.url = f"{base_url.rstrip('/')}/api/v1/properties/get"

    def get(
        self, property_id: int, *, bearer: str, trace_id: str,
        check_in: StayDate | None = None, check_out: StayDate | None = None,
    ) -> PropertyRecord | None:
        body = {"property_id": property_id}
        if check_in is not None and check_out is not None:
            body.update(check_in=check_in.isoformat(), check_out=check_out.isoformat())
        try:
            response = httpx.post(
                self.url, json=body, timeout=3.0,
                headers={"Authorization": bearer, "X-Trace-ID": trace_id},
            )
            if response.status_code == 404:
                error = response.json().get("error")
                if isinstance(error, dict) and error.get("code") == "PROPERTY_NOT_FOUND":
                    return None
            response.raise_for_status()
            result = PropertyRecord.model_validate(response.json()["data"])
            if result.property_id != property_id:
                raise ValueError("Property Service returned a different listing")
            return result
        except (httpx.HTTPError, ValidationError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise AppError(503, "PROPERTY_SERVICE_UNAVAILABLE", "Property details are unavailable.") from exc


def get_property_client() -> PropertyClient:
    return HttpPropertyClient(settings.property_service_url)
