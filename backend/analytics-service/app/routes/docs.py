"""Swagger helpers for documented error responses."""
from typing import Any

from shared.errors import ErrorResponse

_DESCRIPTIONS = {
    401: "Missing, expired or invalid token",
    403: "Not permitted",
    404: "Not found",
    413: "Batch too large",
    422: "Validation failed",
    503: "Dependency unavailable",
}
_META = {"request_id": "3f1b2c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d", "trace_id": "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47"}

UNAUTHORIZED = (401, "UNAUTHORIZED", "Missing or invalid token.")
ROLE_FORBIDDEN = (403, "ROLE_FORBIDDEN", "This action is not allowed for your role.")
VALIDATION = (422, "VALIDATION_ERROR", "One or more fields are invalid.")
INVALID_FILTER = (422, "INVALID_FILTER", "One or more filters are invalid.", {"days": "days must be between 1 and 365."})
AUTH = [UNAUTHORIZED, (401, "TOKEN_EXPIRED", "Token expired.")]


def errors(*specs) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for spec in specs:
        status, code, message, *rest = spec
        fields = rest[0] if rest else None
        entry = out.setdefault(status, {
            "model": ErrorResponse, "description": _DESCRIPTIONS.get(status, "Error"),
            "content": {"application/json": {"examples": {}}},
        })
        entry["content"]["application/json"]["examples"][code] = {
            "summary": code,
            "value": {"error": {"code": code, "message": message, "fields": fields}, "meta": _META},
        }
    return out
