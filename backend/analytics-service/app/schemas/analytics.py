"""Schemas for analytics responses. Requests that are query strings are documented on the routes."""
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="ignore")


class IngestRejection(Strict):
    index: int
    error_code: str
    field: str


class IngestResult(Strict):
    accepted: int
    rejected: int
    rejections: list[IngestRejection]


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[dict] = Field(min_length=1)


class TopItem(Strict):
    property_id: int | str
    title: Optional[str] = None
    city: Optional[str] = None
    value: int | str


class TopProperties(Strict):
    metric: str
    days: int
    items: list[TopItem]


class FunnelStage(Strict):
    stage: str
    count: int


class Funnel(Strict):
    days: int
    stages: list[FunnelStage]
    conversion: dict[str, str]


class GeoItem(Strict):
    city: str
    value: int | str


class Geo(Strict):
    metric: str
    items: list[GeoItem]


class RevenuePoint(Strict):
    date: str
    revenue: str


class RatingPoint(Strict):
    month: str
    rating: str


class HostDashboard(Strict):
    occupancy_rate: Optional[str] = None
    average_nightly_price: Optional[str] = None
    revenue_trend: list[RevenuePoint]
    funnel: dict[str, int]
    cancellations: dict[str, int]
    rating_trend: list[RatingPoint]
    response_time_minutes: Optional[int] = None
    response_rate: Optional[str] = None
    days: int


class DayCount(Strict):
    date: str
    count: int


class SavedPoint(Strict):
    date: str
    saved: int
    unsaved: int


class GuestDashboard(Strict):
    bookings_last_30_days: list[DayCount]
    reservation_status_summary: dict[str, int]
    saved_property_activity: list[SavedPoint]
    average_match_score: Optional[str] = None
    recommendation_approvals: dict[str, int]
    days: int


class TopicCount(Strict):
    topic: str
    count: int


class ConsumerLag(Strict):
    group: str
    topic: str
    lag: int


class PlatformDashboard(Strict):
    events_by_topic: list[TopicCount]
    consumer_lag: list[ConsumerLag]
    throughput_per_sec: str
    error_count: int
    retry_count: int
    dead_letter_count: int
    rejected_envelope_count: int
    avg_workflow_latency_ms: dict[str, Optional[int]]
    minutes: int


class TimelinePoint(Strict):
    trace_id: Optional[str] = None
    agent: Optional[str] = None
    round: int | str
    ms_from_start: int


class AiDashboard(Strict):
    tasks: int
    publication_timeline: list[TimelinePoint]
    avg_disagreement_size: Optional[str] = None
    challenge_count: int
    votes: dict[str, int]
    dissent_rate: Optional[str] = None
    precision_at_10: Optional[str] = None
    recall_at_10: Optional[str] = None
    approval_categories: dict[str, int]
    days: int


class TraceStep(Strict):
    timestamp: Optional[str] = None
    service: Optional[str] = None
    event_type: Optional[str] = None
    status: str
    latency_ms: Optional[int | float] = None
    kafka: Optional[dict] = None


class TraceTimeline(Strict):
    trace_id: Optional[str] = None
    steps: list[TraceStep]
    total_duration_ms: int
