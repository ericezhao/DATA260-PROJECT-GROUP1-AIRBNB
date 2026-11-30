"""Wire formats: money as "189.00", timestamps as UTC "2026-11-02T18:30:00Z"."""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

CENT = Decimal("0.01")


def money(v) -> str:
    return f"{Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP):.2f}"


def money_or_none(v) -> Optional[str]:
    return None if v is None else money(v)


def utc_z(dt: Optional[datetime]) -> Optional[str]:
    """MySQL DATETIME values are stored in UTC without a zone."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
