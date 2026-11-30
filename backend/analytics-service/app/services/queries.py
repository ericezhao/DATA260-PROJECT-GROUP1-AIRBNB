"""Load stored events and shape the analytics responses."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.services import metrics
from shared.auth import CurrentUser
from shared.errors import AppError

TOP_METRICS = {"views", "saves", "bookings", "revenue", "rating"}
GEO_METRICS = {"searches", "bookings", "revenue"}
TOP_TYPES = {
    "views": ["property.viewed"],
    "saves": ["property.saved"],
    "bookings": ["booking.approved"],
    "revenue": ["booking.approved"],
    "rating": ["review.created"],
}
FUNNEL_TYPES = ["property.viewed", "property.saved", "booking.requested", "booking.approved", "booking.cancelled"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def require_days(days: int) -> int:
    if days < 1 or days > 365:
        raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                       fields={"days": "days must be between 1 and 365."})
    return days


def require_limit(limit: int) -> int:
    if limit < 1 or limit > 50:
        raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                       fields={"limit": "limit must be between 1 and 50."})
    return limit


def require_minutes(minutes: int) -> int:
    if minutes < 1 or minutes > 1440:
        raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                       fields={"minutes": "minutes must be between 1 and 1440."})
    return minutes


def _since(now: datetime, days: int) -> datetime:
    return now - timedelta(days=days)


def _directory(store: Any) -> dict:
    return metrics.build_directory(store.find_events(event_types=list(metrics.PROPERTY_LIFECYCLE)))


def _scope_host(directory: dict, user: CurrentUser, property_id: Optional[str]) -> set[str]:
    owned = metrics.owned_ids(directory, user.user_id)
    if property_id is None:
        return owned
    if not metrics.host_owns(directory, property_id, user.user_id):
        raise AppError(403, "NOT_PROPERTY_HOST", "You can only view analytics for your own listings.",
                       fields={"property_id": "This listing belongs to another host."})
    return {str(property_id)}


def top_properties(store: Any, user: CurrentUser, *, metric: str, days: int, city: Optional[str], limit: int, now: Optional[datetime] = None) -> dict:
    if metric not in TOP_METRICS:
        raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                       fields={"metric": "metric must be views, saves, bookings, revenue, or rating."})
    if city is not None and not city.strip():
        raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                       fields={"city": "city cannot be empty."})
    if metric == "revenue" and user.role != "admin":
        raise AppError(403, "ROLE_FORBIDDEN", "Revenue is visible to admins only.")
    days, limit = require_days(days), require_limit(limit)
    now = now or utc_now()
    directory = _directory(store)
    events = store.find_events(event_types=TOP_TYPES[metric] + (["booking.pending"] if metric == "revenue" else []), since=_since(now, days), until=now)
    return metrics.top_properties(events, directory, metric=metric, days=days, city=city, limit=limit)


def funnel(store: Any, user: CurrentUser, *, days: int, property_id: Optional[str], now: Optional[datetime] = None) -> dict:
    days = require_days(days)
    now = now or utc_now()
    directory = _directory(store)
    if user.role == "host":
        allowed = _scope_host(directory, user, property_id)
    elif property_id:
        allowed = {str(property_id)}
    else:
        allowed = None
    events = store.find_events(event_types=FUNNEL_TYPES, since=_since(now, days), until=now)
    return metrics.funnel(events, days=days, property_ids=allowed, today=now.date())


def geo(store: Any, user: CurrentUser, *, metric: str, days: int, now: Optional[datetime] = None) -> dict:
    if metric not in GEO_METRICS:
        raise AppError(422, "INVALID_FILTER", "One or more filters are invalid.",
                       fields={"metric": "metric must be searches, bookings, or revenue."})
    if metric == "revenue" and user.role != "admin":
        raise AppError(403, "ROLE_FORBIDDEN", "Revenue is visible to admins only.")
    days = require_days(days)
    now = now or utc_now()
    directory = _directory(store)
    property_ids = metrics.owned_ids(directory, user.user_id) if user.role == "host" and metric != "searches" else None
    types = ["ui.search_performed"] if metric == "searches" else ["booking.approved"]
    if metric == "revenue":
        types = ["booking.approved", "booking.pending"]
    events = store.find_events(event_types=types, since=_since(now, days), until=now)
    return metrics.geo(events, directory, metric=metric, days=days, property_ids=property_ids)


def host_dashboard(store: Any, user: CurrentUser, *, days: int, property_id: Optional[str], now: Optional[datetime] = None) -> dict:
    days = require_days(days)
    now = now or utc_now()
    directory = _directory(store)
    allowed = _scope_host(directory, user, property_id)
    since = _since(now, days)
    events = store.find_events(since=since, until=now)
    return metrics.host_dashboard(
        events, directory, days=days, host_id=user.user_id, property_ids=allowed,
        window_start=since.date(), window_end=now.date(),
    )


def guest_dashboard(store: Any, user: CurrentUser, *, days: int, now: Optional[datetime] = None) -> dict:
    days = require_days(days)
    now = now or utc_now()
    events = store.find_events(since=_since(now, days), until=now)
    return metrics.guest_dashboard(events, days=days, guest_id=user.user_id)


def platform_dashboard(store: Any, *, minutes: int, now: Optional[datetime] = None) -> dict:
    minutes = require_minutes(minutes)
    now = now or utc_now()
    since = now - timedelta(minutes=minutes)
    body = metrics.platform_dashboard(
        store.find_events(since=since, until=now),
        store.find_service_logs(since=since, until=now),
        store.find_dlq(since=since, until=now),
        minutes=minutes,
    )
    return body


def ai_dashboard(store: Any, *, days: int, now: Optional[datetime] = None) -> dict:
    days = require_days(days)
    now = now or utc_now()
    events = store.find_events(since=_since(now, days), until=now)
    return metrics.ai_dashboard(events, store.latest_benchmark(), days=days)


def trace(store: Any, trace_id: str) -> dict:
    body = metrics.trace_timeline(
        store.find_events(trace_id=trace_id),
        store.find_service_logs(trace_id=trace_id),
    )
    if body is None:
        raise AppError(404, "TRACE_NOT_FOUND", "No events are stored for this trace.", fields={"trace_id": trace_id})
    return body
