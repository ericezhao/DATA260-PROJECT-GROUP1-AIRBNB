"""Analytics query routes (API design section 11)."""
import logging

from fastapi import APIRouter, Depends, Query, Request
from pymongo.errors import PyMongoError

from app.config import settings
from app.kafka.lag import safe_consumer_lag
from app.routes.docs import AUTH, INVALID_FILTER, ROLE_FORBIDDEN, errors
from app.schemas.analytics import (
    AiDashboard, Funnel, Geo, GuestDashboard, HostDashboard, PlatformDashboard, TopProperties, TraceTimeline,
)
from app.services import queries
from app.store import mongo_store
from shared.auth import CurrentUser, require_role
from shared.errors import AppError
from shared.responses import Envelope, ok

logger = logging.getLogger("analytics.routes")
router = APIRouter(prefix="/analytics", tags=["analytics"])

NOT_HOST = (403, "NOT_PROPERTY_HOST", "You can only view analytics for your own listings.")
REVENUE = (403, "ROLE_FORBIDDEN", "Revenue is visible to admins only.")


def get_store():
    return mongo_store()


def _run(fn):
    try:
        return fn()
    except PyMongoError as exc:
        logger.warning("analytics_db_unavailable error=%s", exc)
        raise AppError(503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable.") from exc


@router.get(
    "/properties/top", response_model=Envelope[TopProperties], summary="Top properties by a metric",
    description="Counts come from event_log. metric is views (property.viewed), saves (property.saved), "
                "bookings (booking.approved), revenue (booking.approved money, admin only) or rating "
                "(mean review.created rating). days is 1-365, limit is 1-50.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, REVENUE, INVALID_FILTER),
)
def properties_top(
    request: Request,
    metric: str = Query(default="bookings"),
    days: int = Query(default=30),
    city: str | None = Query(default=None),
    limit: int = Query(default=10),
    user: CurrentUser = Depends(require_role("guest", "host", "admin")),
    store=Depends(get_store),
):
    return ok(_run(lambda: queries.top_properties(store, user, metric=metric, days=days, city=city, limit=limit)), request)


@router.get(
    "/funnel", response_model=Envelope[Funnel], summary="Views-to-booking funnel",
    description="Stages are property.viewed, property.saved, booking.requested, booking.approved, and approved "
                "stays whose check_out is today or earlier. Hosts are limited to their own listings.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, NOT_HOST, INVALID_FILTER),
)
def views_funnel(
    request: Request,
    days: int = Query(default=30),
    property_id: str | None = Query(default=None),
    user: CurrentUser = Depends(require_role("host", "admin")),
    store=Depends(get_store),
):
    return ok(_run(lambda: queries.funnel(store, user, days=days, property_id=property_id)), request)


@router.get(
    "/geo", response_model=Envelope[Geo], summary="Activity grouped by city",
    description="searches counts ui.search_performed by location. bookings and revenue use booking.approved. "
                "Hosts see bookings and revenue for their own listings; search counts are platform-wide. "
                "Revenue is admin only.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, REVENUE, INVALID_FILTER),
)
def geo_activity(
    request: Request,
    metric: str = Query(default="bookings"),
    days: int = Query(default=30),
    user: CurrentUser = Depends(require_role("host", "admin")),
    store=Depends(get_store),
):
    return ok(_run(lambda: queries.geo(store, user, metric=metric, days=days)), request)


@router.get(
    "/host/dashboard", response_model=Envelope[HostDashboard], summary="Host dashboard",
    description="Occupancy, price, revenue, funnel, cancellations, ratings and reply time for the signed-in host. "
                "occupancy_rate is booked nights divided by available nights in the window. "
                "response_rate is the share of guest-initiated threads answered within 24 hours.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, NOT_HOST, INVALID_FILTER),
)
def host_dashboard(
    request: Request,
    days: int = Query(default=30),
    property_id: str | None = Query(default=None),
    user: CurrentUser = Depends(require_role("host")),
    store=Depends(get_store),
):
    return ok(_run(lambda: queries.host_dashboard(store, user, days=days, property_id=property_id)), request)


@router.get(
    "/guest/dashboard", response_model=Envelope[GuestDashboard], summary="Guest dashboard",
    description="Bookings, reservation status, saves and recommendation outcomes for the signed-in guest.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, INVALID_FILTER),
)
def guest_dashboard(
    request: Request,
    days: int = Query(default=30),
    user: CurrentUser = Depends(require_role("guest")),
    store=Depends(get_store),
):
    return ok(_run(lambda: queries.guest_dashboard(store, user, days=days)), request)


@router.get(
    "/platform/dashboard", response_model=Envelope[PlatformDashboard], summary="Platform health dashboard",
    description="Event counts, throughput, errors, retries and dead letters from event_log, service_logs and "
                "dlq_records. consumer_lag is read from the Kafka admin API and is empty when the broker is down.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, INVALID_FILTER, (503, "SERVICE_UNAVAILABLE", "Analytics database is unavailable.")),
)
def platform_dashboard(
    request: Request,
    minutes: int = Query(default=60),
    user: CurrentUser = Depends(require_role("admin")),
    store=Depends(get_store),
):
    del user
    body = _run(lambda: queries.platform_dashboard(store, minutes=minutes))
    body["consumer_lag"] = safe_consumer_lag(settings.kafka_bootstrap_servers)
    return ok(body, request)


@router.get(
    "/ai/dashboard", response_model=Envelope[AiDashboard], summary="AI debate and evaluation dashboard",
    description="Debate timeline, disagreement, votes, dissent and human approval counts from AI Kafka events. "
                "precision_at_10 and recall_at_10 come from the latest benchmark_runs document when Angela's "
                "service has stored one.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, INVALID_FILTER),
)
def ai_dashboard(
    request: Request,
    days: int = Query(default=30),
    user: CurrentUser = Depends(require_role("admin")),
    store=Depends(get_store),
):
    del user
    return ok(_run(lambda: queries.ai_dashboard(store, days=days)), request)


@router.get(
    "/traces/{trace_id}", response_model=Envelope[TraceTimeline], summary="Ordered timeline of one workflow",
    description="Every stored event and service log with this trace_id, oldest first. Used to show one booking "
                "or one recommendation in the demonstration.",
    responses=errors(*AUTH, ROLE_FORBIDDEN, (404, "TRACE_NOT_FOUND", "No events are stored for this trace.")),
)
def trace_lookup(
    trace_id: str,
    request: Request,
    user: CurrentUser = Depends(require_role("admin")),
    store=Depends(get_store),
):
    del user
    return ok(_run(lambda: queries.trace(store, trace_id)), request)
