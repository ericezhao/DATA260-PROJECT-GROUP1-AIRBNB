"""Swagger helpers: documented error responses with examples (documentation only)."""
from typing import Any

from shared.errors import ErrorResponse

_DESCRIPTIONS = {
    400: "Bad request", 401: "Missing, expired or invalid token", 403: "Not permitted",
    404: "Not found or not visible to the caller", 409: "Conflict", 422: "Validation failed",
    429: "Rate limit reached (100 requests per minute per user)",
    500: "Unexpected server failure", 503: "Dependency unavailable; nothing was saved",
}
_META = {"request_id": "3f1b2c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d", "trace_id": "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47"}

UNAUTHORIZED = (401, "UNAUTHORIZED", "Missing or invalid token.")
TOKEN_EXPIRED = (401, "TOKEN_EXPIRED", "Token expired.")
RATE_LIMITED = (429, "RATE_LIMITED", "Too many requests: at most 100 per minute. Please wait and try again.",
                {"retry_after_seconds": 17})
AUTH = [UNAUTHORIZED, TOKEN_EXPIRED, RATE_LIMITED]
ROLE_FORBIDDEN = (403, "ROLE_FORBIDDEN", "This action is not allowed for your role.")
NOT_OWNER = (403, "NOT_PROPERTY_OWNER", "You can only change your own listings.")
PROPERTY_NOT_FOUND = (404, "PROPERTY_NOT_FOUND", "Property not found.")
INVALID_DATE_RANGE = (422, "INVALID_DATE_RANGE", "check_out must be after check_in.",
                      {"check_out": "check_out must be after check_in."})
VALIDATION = (422, "VALIDATION_ERROR", "One or more fields are invalid.",
              {"property_id": "Input should be greater than or equal to 1"})
BROKER_DOWN = (503, "BROKER_UNAVAILABLE", "Event broker unavailable. Nothing was saved; please try again.")

X_CACHE = {"X-Cache": {"description": "HIT, MISS or BYPASS (Redis unavailable)", "schema": {"type": "string"}}}


def errors(*specs) -> dict[int, dict[str, Any]]:
    """errors((404, "PROPERTY_NOT_FOUND", "Property not found."), ...) -> FastAPI `responses=` dict."""
    out: dict[int, dict[str, Any]] = {}
    for spec in specs:
        status, code, message, *rest = spec
        fields = rest[0] if rest else None
        entry = out.setdefault(status, {"model": ErrorResponse, "description": _DESCRIPTIONS.get(status, "Error"),
                                        "content": {"application/json": {"examples": {}}}})
        entry["content"]["application/json"]["examples"][code] = {
            "summary": code,
            "value": {"error": {"code": code, "message": message, "fields": fields}, "meta": _META},
        }
    return out


def ok_doc(model, description: str = "Success", status: int = 200, headers: dict | None = None) -> dict:
    entry: dict[str, Any] = {"model": model, "description": description}
    if headers:
        entry["headers"] = headers
    return {status: entry}

FIELD_NOT_EDITABLE = (422, "FIELD_NOT_EDITABLE", "One or more fields cannot be changed.",
                      {"host_id": "This field is not editable."})
VERSION_CONFLICT = (409, "VERSION_CONFLICT", "The listing was changed by someone else. Reload and try again.",
                    {"current_version": 4})
UPCOMING = (409, "PROPERTY_HAS_UPCOMING_RESERVATIONS",
            "This listing has upcoming held or booked dates. Cancel those reservations first.")
ALREADY_SAVED = (409, "ALREADY_SAVED", "You already saved this property.")
SAVED_NOT_FOUND = (404, "SAVED_PROPERTY_NOT_FOUND", "This property is not in your saved list.")
AVAIL_NOT_FOUND = (404, "AVAILABILITY_NOT_FOUND", "Availability block not found.",
                   {"changes.1.availability_id": "No such block on this listing."})
AVAIL_CONFLICT = (409, "AVAILABILITY_VERSION_CONFLICT",
                  "Availability was changed by someone else. Reload the calendar and try again.",
                  {"current_version": 8})
OVERLAPS = (409, "OVERLAPS_RESERVATION",
            "These dates overlap a guest reservation. Reservation dates can only change through bookings.",
            {"changes.0": "Overlaps held dates 2026-12-18 to 2026-12-20."})
INVALID_FILTER = (422, "INVALID_FILTER", "One or more filters are invalid.",
                  {"status.0": "Input should be 'draft', 'active' or 'inactive'"})
NO_CONTENT = {204: {"description": "Done (no body)"}}
