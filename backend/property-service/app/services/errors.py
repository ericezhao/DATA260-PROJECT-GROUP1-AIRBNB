"""Error constructors with the exact codes from API doc section 7."""
from shared.errors import AppError


def property_not_found() -> AppError:
    return AppError(404, "PROPERTY_NOT_FOUND", "Property not found.")


def invalid_date_range(fields: dict | None = None) -> AppError:
    fields = fields or {"check_out": "check_out must be after check_in."}
    return AppError(422, "INVALID_DATE_RANGE", next(iter(fields.values())), fields=fields)
