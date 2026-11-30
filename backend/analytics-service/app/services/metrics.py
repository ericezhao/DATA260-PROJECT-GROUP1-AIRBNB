"""Dashboard math. Every figure is derived from stored events. Nothing here is a sample value.

Payload fields are the ones frozen in the API design document. Missing fields are
skipped. Names that are not in that contract are not read.

- property.created: property_id, host_id, city, property_type, nightly_price, capacity, status
- property.updated: property_id, host_id, version, changed_fields, and nightly_price,
  status, amenities only when they changed
- property.deleted: property_id, host_id, deleted_datetime
- property.viewed: property_id, guest_id, optional check_in/check_out, source
- property.saved / property.unsaved: property_id, guest_id
- availability.updated: property_id, availability_version, cause, reservation_id,
  unavailable_ranges[{start_date, end_date}]  (end is exclusive, same as bookings)
- booking.pending: price_breakdown.total (revenue). booking.approved carries dates, not price
- booking.cancelled: cancelled_by
- review.created: rating
- message.sent: thread_id, sender_id, receiver_id, is_first_guest_message
- debate.round.1: disagreement.size, challenges[]
- debate.round.2: vote.choice
- ai.results: confidence, consensus
- ai.decisions: decision
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

PROPERTY_LIFECYCLE = ("property.created", "property.updated", "property.deleted")
TERMINAL_BOOKING = (
    "booking.pending", "booking.approved", "booking.rejected", "booking.declined", "booking.cancelled",
)
def property_id(event: dict) -> Optional[str]:
    payload = event.get("payload") or {}
    if payload.get("property_id") is not None:
        return str(payload["property_id"])
    entity = event.get("entity") or {}
    if entity.get("entity_type") == "property" and entity.get("entity_id"):
        return str(entity["entity_id"])
    return None


def display_id(pid: str) -> int | str:
    return int(pid) if pid.isdigit() else pid


def _payload(event: dict) -> dict:
    payload = event.get("payload") or {}
    return payload if isinstance(payload, dict) else {}


def parse_day(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def night_count(check_in: Any, check_out: Any) -> int:
    start, end = parse_day(check_in), parse_day(check_out)
    if not start or not end:
        return 0
    return max(0, (end - start).days)


def nights_in_window(check_in: Any, check_out: Any, start: date, end: date) -> int:
    """Nights of [check_in, check_out) that fall on start..end inclusive."""
    stay_start, stay_end = parse_day(check_in), parse_day(check_out)
    if not stay_start or not stay_end:
        return 0
    window_end = end + timedelta(days=1)
    lo = max(stay_start, start)
    hi = min(stay_end, window_end)
    return max(0, (hi - lo).days)


def reservation_id(event: dict) -> Optional[str]:
    payload = _payload(event)
    if payload.get("reservation_id"):
        return str(payload["reservation_id"])
    entity = event.get("entity") or {}
    if entity.get("entity_type") == "reservation" and entity.get("entity_id"):
        return str(entity["entity_id"])
    return None


def price_breakdown_total(payload: dict) -> Optional[Decimal]:
    """booking.pending stores money in price_breakdown, not on the booking itself."""
    breakdown = payload.get("price_breakdown")
    if not isinstance(breakdown, dict):
        return None
    for key in ("total", "subtotal"):
        if breakdown.get(key) is None:
            continue
        try:
            return Decimal(str(breakdown[key]))
        except InvalidOperation:
            continue
    return None


def pending_totals(events: list[dict]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for event in events:
        if event.get("event_type") != "booking.pending":
            continue
        rid = reservation_id(event)
        amount = price_breakdown_total(_payload(event))
        if rid and amount is not None:
            totals[rid] = amount
    return totals


def approved_revenue(event: dict, totals: dict[str, Decimal]) -> Optional[Decimal]:
    if event.get("event_type") != "booking.approved":
        return None
    return totals.get(reservation_id(event) or "")


def money_str(value: Decimal | int | float | str) -> str:
    return f"{Decimal(str(value)).quantize(Decimal('0.01'))}"


def ratio(numerator: float, denominator: float, places: int = 3) -> str:
    if denominator == 0:
        return f"{0:.{places}f}"
    return f"{(numerator / denominator):.{places}f}"


def build_directory(events: list[dict]) -> dict[str, dict]:
    ordered = sorted(events, key=lambda e: (e.get("timestamp") or datetime.min.replace(tzinfo=timezone.utc), e.get("event_id", "")))
    directory: dict[str, dict] = {}
    for event in ordered:
        pid = property_id(event)
        if not pid or event.get("event_type") not in PROPERTY_LIFECYCLE:
            continue
        if event["event_type"] == "property.deleted":
            if pid in directory:
                directory[pid]["status"] = "deleted"
            continue
        current = directory.get(pid, {
            "property_id": display_id(pid), "host_id": None, "title": None,
            "city": None, "nightly_price": None, "status": "active",
        })
        payload = _payload(event)
        if payload.get("host_id") is not None:
            current["host_id"] = str(payload["host_id"]).removeprefix("host:")
        elif str(event.get("actor_id", "")).startswith("host:"):
            current["host_id"] = event["actor_id"].split(":", 1)[1]
        # title is a listing field, not a property.* Kafka payload field.
        if payload.get("city"):
            current["city"] = payload["city"]
        if payload.get("nightly_price") is not None:
            current["nightly_price"] = payload["nightly_price"]
        if payload.get("status"):
            current["status"] = payload["status"]
        current["property_id"] = display_id(pid)
        directory[pid] = current
    return directory


def owned_ids(directory: dict[str, dict], user_id: str) -> set[str]:
    return {pid for pid, rec in directory.items() if str(rec.get("host_id")) == str(user_id) and rec.get("status") not in ("deleted", "draft", "inactive")}


def host_owns(directory: dict[str, dict], pid: str, user_id: str) -> bool:
    rec = directory.get(str(pid))
    return bool(rec) and str(rec.get("host_id")) == str(user_id)


def _day_key(event: dict) -> Optional[str]:
    ts = event.get("timestamp")
    if isinstance(ts, datetime):
        return ts.astimezone(timezone.utc).date().isoformat()
    return None


def _month_key(event: dict) -> Optional[str]:
    ts = event.get("timestamp")
    if isinstance(ts, datetime):
        day = ts.astimezone(timezone.utc).date()
        return f"{day.year:04d}-{day.month:02d}"
    return None


def top_properties(
    events: list[dict],
    directory: dict[str, dict],
    *,
    metric: str,
    days: int,
    city: Optional[str],
    limit: int,
) -> dict:
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    ratings: dict[str, list[Decimal]] = defaultdict(list)
    prices = pending_totals(events)
    for event in events:
        pid = property_id(event)
        if not pid or directory.get(pid, {}).get("status") == "deleted":
            continue
        kind = event.get("event_type")
        if metric == "views" and kind == "property.viewed":
            totals[pid] += 1
        elif metric == "saves" and kind == "property.saved":
            totals[pid] += 1
        elif metric == "bookings" and kind == "booking.approved":
            totals[pid] += 1
        elif metric == "revenue" and kind == "booking.approved":
            amount = approved_revenue(event, prices)
            if amount is not None:
                totals[pid] += amount
        elif metric == "rating" and kind == "review.created":
            raw = _payload(event).get("rating")
            if raw is not None:
                try:
                    ratings[pid].append(Decimal(str(raw)))
                except InvalidOperation:
                    pass
    if metric == "rating":
        scored = {pid: (sum(vals) / len(vals)) for pid, vals in ratings.items() if vals}
    else:
        scored = {pid: value for pid, value in totals.items() if value > 0}
    if city:
        wanted = city.casefold()
        scored = {pid: value for pid, value in scored.items() if str(directory.get(pid, {}).get("city") or "").casefold() == wanted}
    ranked = sorted(scored.items(), key=lambda item: (-item[1], item[0]))[:limit]
    items = []
    for pid, value in ranked:
        rec = directory.get(pid, {})
        shown: int | str = money_str(value) if metric == "revenue" else (ratio(float(value), 1, 2) if metric == "rating" else int(value))
        items.append({
            "property_id": rec.get("property_id", display_id(pid)),
            "title": rec.get("title"),
            "city": rec.get("city"),
            "value": shown,
        })
    return {"metric": metric, "days": days, "items": items}


def cancelled_before_check_in(events: list[dict]) -> set[str]:
    """Reservations cancelled on a date earlier than check_in.

    A later booking.cancelled does not undo an approval that already became a stay.
    The check-in date is taken from the cancellation when present, otherwise from
    the matching booking.approved event.
    """
    check_ins: dict[str, date] = {}
    for event in events:
        if event.get("event_type") not in ("booking.approved", "booking.cancelled"):
            continue
        rid = reservation_id(event)
        day = parse_day(_payload(event).get("check_in"))
        if rid and day and rid not in check_ins:
            check_ins[rid] = day
    dropped: set[str] = set()
    for event in events:
        if event.get("event_type") != "booking.cancelled":
            continue
        rid = reservation_id(event)
        ts = event.get("timestamp")
        if not rid or not isinstance(ts, datetime):
            continue
        check_in = parse_day(_payload(event).get("check_in")) or check_ins.get(rid)
        if check_in is not None and ts.astimezone(timezone.utc).date() < check_in:
            dropped.add(rid)
    return dropped


def funnel(events: list[dict], *, days: int, property_ids: Optional[set[str]] = None, today: Optional[date] = None) -> dict:
    counts = {"viewed": 0, "saved": 0, "requested": 0, "approved": 0, "completed": 0}
    today = today or datetime.now(timezone.utc).date()
    dropped = cancelled_before_check_in(events)
    for event in events:
        pid = property_id(event)
        if property_ids is not None and pid not in property_ids:
            continue
        kind = event.get("event_type")
        if kind == "property.viewed":
            counts["viewed"] += 1
        elif kind == "property.saved":
            counts["saved"] += 1
        elif kind == "booking.requested":
            counts["requested"] += 1
        elif kind == "booking.approved":
            counts["approved"] += 1
            if reservation_id(event) in dropped:
                continue
            check_out = parse_day(_payload(event).get("check_out"))
            if check_out is not None and check_out <= today:
                counts["completed"] += 1
    stages = [{"stage": name, "count": counts[name]} for name in ("viewed", "saved", "requested", "approved", "completed")]
    return {
        "days": days,
        "stages": stages,
        "conversion": {
            "view_to_request": ratio(counts["requested"], counts["viewed"]),
            "request_to_approved": ratio(counts["approved"], counts["requested"]),
        },
    }


def geo(events: list[dict], directory: dict[str, dict], *, metric: str, days: int, property_ids: Optional[set[str]] = None) -> dict:
    buckets: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    prices = pending_totals(events)
    for event in events:
        kind = event.get("event_type")
        payload = _payload(event)
        if metric == "searches" and kind == "ui.search_performed":
            city = payload.get("city") or payload.get("location")
            if city:
                buckets[str(city)] += 1
            continue
        pid = property_id(event)
        if property_ids is not None and pid not in property_ids:
            continue
        if metric == "bookings" and kind == "booking.approved":
            city = (directory.get(pid or "", {}) or {}).get("city") or payload.get("city")
            if city:
                buckets[str(city)] += 1
        elif metric == "revenue" and kind == "booking.approved":
            city = (directory.get(pid or "", {}) or {}).get("city") or payload.get("city")
            amount = approved_revenue(event, prices)
            if city and amount is not None:
                buckets[str(city)] += amount
    items = []
    for city, value in sorted(buckets.items(), key=lambda item: (-item[1], item[0])):
        shown: int | str = money_str(value) if metric == "revenue" else int(value)
        items.append({"city": city, "value": shown})
    return {"metric": metric, "items": items}


def _actor_user(actor_id: str) -> tuple[Optional[str], Optional[str]]:
    if not actor_id or ":" not in actor_id:
        return None, None
    role, uid = actor_id.split(":", 1)
    return role, uid


def guest_dashboard(events: list[dict], *, days: int, guest_id: str) -> dict:
    guest_actor = f"guest:{guest_id}"
    bookings_by_day: dict[str, int] = defaultdict(int)
    status_rank = {
        "booking.requested": "pending_host",
        "booking.pending": "pending_host",
        "booking.approved": "approved",
        "booking.declined": "declined",
        "booking.cancelled": "cancelled",
        "booking.rejected": "rejected",
    }
    latest: dict[str, tuple[datetime, str]] = {}
    saved_by_day: dict[str, dict[str, int]] = defaultdict(lambda: {"saved": 0, "unsaved": 0})
    guest_traces: set[str] = set()

    def involves_guest(event: dict) -> bool:
        if event.get("actor_id") == guest_actor:
            return True
        guest = _payload(event).get("guest_id")
        return guest is not None and str(guest).removeprefix("guest:") == str(guest_id)

    for event in events:
        if involves_guest(event) and event.get("trace_id"):
            guest_traces.add(event["trace_id"])
        kind = event.get("event_type")
        if kind == "booking.approved" and involves_guest(event):
            day = _day_key(event)
            if day:
                bookings_by_day[day] += 1
        if kind in status_rank and involves_guest(event):
            reservation = _payload(event).get("reservation_id") or (event.get("entity") or {}).get("entity_id")
            ts = event.get("timestamp")
            if reservation and isinstance(ts, datetime):
                prev = latest.get(str(reservation))
                if prev is None or ts >= prev[0]:
                    latest[str(reservation)] = (ts, status_rank[kind])
        if involves_guest(event) and kind in ("property.saved", "property.unsaved"):
            day = _day_key(event)
            if day:
                saved_by_day[day]["saved" if kind == "property.saved" else "unsaved"] += 1

    summary = {"pending_host": 0, "approved": 0, "cancelled": 0, "declined": 0, "rejected": 0}
    for _, status in latest.values():
        summary[status] += 1

    scores = []
    approvals = {"approved": 0, "edited": 0, "rejected": 0}
    for event in events:
        if event.get("trace_id") not in guest_traces and not involves_guest(event):
            continue
        kind = event.get("event_type")
        payload = _payload(event)
        if kind == "ai.results" and payload.get("confidence") is not None:
            try:
                scores.append(Decimal(str(payload["confidence"])))
            except InvalidOperation:
                pass
        if kind == "ai.decisions":
            decision = payload.get("decision")
            if decision in approvals:
                approvals[decision] += 1

    return {
        "bookings_last_30_days": [{"date": day, "count": bookings_by_day[day]} for day in sorted(bookings_by_day)],
        "reservation_status_summary": summary,
        "saved_property_activity": [
            {"date": day, "saved": saved_by_day[day]["saved"], "unsaved": saved_by_day[day]["unsaved"]}
            for day in sorted(saved_by_day)
        ],
        "average_match_score": ratio(float(sum(scores) / len(scores)), 1, 2) if scores else None,
        "recommendation_approvals": approvals,
        "days": days,
    }


def _host_message(event: dict, host_id: str) -> bool:
    payload = _payload(event)
    host_actor = f"host:{host_id}"
    return event.get("actor_id") == host_actor or payload.get("sender_id") == host_actor or payload.get("receiver_id") == host_actor or str(payload.get("host_id") or "").removeprefix("host:") == str(host_id)


def host_response(events: list[dict], host_id: str) -> tuple[Optional[int], Optional[str]]:
    """Median first-reply minutes and 24h response rate from message.sent events."""
    first_guest: dict[str, datetime] = {}
    first_reply: dict[str, datetime] = {}
    for event in sorted(events, key=lambda e: e.get("timestamp") or datetime.min.replace(tzinfo=timezone.utc)):
        if event.get("event_type") != "message.sent" or not _host_message(event, host_id):
            continue
        payload = _payload(event)
        thread = str(payload.get("thread_id") or "")
        if not thread or not isinstance(event.get("timestamp"), datetime):
            continue
        sender = str(payload.get("sender_id") or event.get("actor_id") or "")
        if payload.get("is_first_guest_message") or sender.startswith("guest:"):
            if payload.get("is_first_guest_message") and thread not in first_guest:
                first_guest[thread] = event["timestamp"]
            continue
        if sender.startswith("host:") and thread not in first_reply:
            first_reply[thread] = event["timestamp"]
    if not first_guest:
        return None, None
    delays = []
    answered = 0
    for thread, asked_at in first_guest.items():
        replied_at = first_reply.get(thread)
        if replied_at is None or replied_at < asked_at:
            continue
        delta = replied_at - asked_at
        delays.append(delta.total_seconds() / 60)
        if delta <= timedelta(hours=24):
            answered += 1
    rate = ratio(answered, len(first_guest), 2)
    if not delays:
        return None, rate
    ordered = sorted(delays)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return int(round(median)), rate


def _dates_between(start: date, end: date) -> set[date]:
    days: set[date] = set()
    cursor = start
    while cursor < end:
        days.add(cursor)
        cursor += timedelta(days=1)
    return days


def _stay_dates(check_in: Any, check_out: Any, window_start: date, window_end: date) -> set[date]:
    start, end = parse_day(check_in), parse_day(check_out)
    if not start or not end:
        return set()
    lo = max(start, window_start)
    hi = min(end, window_end + timedelta(days=1))
    if hi <= lo:
        return set()
    return _dates_between(lo, hi)


def _range_dates(ranges: Any, window_start: date, window_end: date) -> set[date]:
    if not isinstance(ranges, list):
        return set()
    covered: set[date] = set()
    for item in ranges:
        if isinstance(item, dict):
            covered |= _stay_dates(item.get("start_date"), item.get("end_date"), window_start, window_end)
    return covered


def host_dashboard(
    events: list[dict],
    directory: dict[str, dict],
    *,
    days: int,
    host_id: str,
    property_ids: set[str],
    window_start: date,
    window_end: date,
) -> dict:
    scoped = [e for e in events if property_id(e) in property_ids or (e.get("event_type") == "message.sent" and _host_message(e, host_id))]
    nightly_prices = []
    for pid in property_ids:
        raw = directory.get(pid, {}).get("nightly_price")
        if raw is not None:
            try:
                nightly_prices.append(Decimal(str(raw)))
            except InvalidOperation:
                pass
    booking_prices = pending_totals(scoped)
    dropped = cancelled_before_check_in(scoped)
    available = 0
    booked_dates: dict[str, set[date]] = defaultdict(set)
    for event in scoped:
        if event.get("event_type") != "booking.approved" or reservation_id(event) in dropped:
            continue
        pid = property_id(event)
        if not pid:
            continue
        booked_dates[pid] |= _stay_dates(_payload(event).get("check_in"), _payload(event).get("check_out"), window_start, window_end)
    latest_availability: dict[str, dict] = {}
    for event in scoped:
        if event.get("event_type") != "availability.updated":
            continue
        pid = property_id(event)
        ts = event.get("timestamp")
        prev = latest_availability.get(pid) if pid else None
        if pid and (prev is None or not isinstance(prev.get("timestamp"), datetime) or (isinstance(ts, datetime) and ts >= prev["timestamp"])):
            latest_availability[pid] = event
    calendar = (window_end - window_start).days + 1
    for pid in property_ids:
        blocked = _range_dates(_payload(latest_availability.get(pid, {})).get("unavailable_ranges"), window_start, window_end)
        host_blocked = blocked - booked_dates.get(pid, set())
        available += max(0, calendar - len(host_blocked))
    booked = sum(len(days) for days in booked_dates.values())
    revenue_by_day: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    funnel_counts = {"viewed": 0, "requested": 0, "approved": 0}
    cancellations = {"by_guest": 0, "by_host": 0}
    ratings: dict[str, list[Decimal]] = defaultdict(list)
    for event in scoped:
        kind = event.get("event_type")
        payload = _payload(event)
        if kind == "property.viewed":
            funnel_counts["viewed"] += 1
        elif kind == "booking.requested":
            funnel_counts["requested"] += 1
        elif kind == "booking.approved":
            funnel_counts["approved"] += 1
            amount = approved_revenue(event, booking_prices)
            day = _day_key(event)
            if amount is not None and day:
                revenue_by_day[day] += amount
        elif kind == "booking.cancelled":
            who = str(payload.get("cancelled_by") or "")
            actor_role, _ = _actor_user(str(event.get("actor_id") or ""))
            if who == "guest" or actor_role == "guest":
                cancellations["by_guest"] += 1
            elif who == "host" or actor_role == "host":
                cancellations["by_host"] += 1
        elif kind == "review.created" and payload.get("rating") is not None:
            month = _month_key(event)
            try:
                score = Decimal(str(payload["rating"]))
            except InvalidOperation:
                continue
            if month:
                ratings[month].append(score)
    minutes, rate = host_response(scoped, host_id)
    occupancy = ratio(booked, available, 2) if property_ids and available else None
    return {
        "occupancy_rate": occupancy,
        "average_nightly_price": money_str(sum(nightly_prices) / len(nightly_prices)) if nightly_prices else None,
        "revenue_trend": [{"date": day, "revenue": money_str(revenue_by_day[day])} for day in sorted(revenue_by_day)],
        "funnel": funnel_counts,
        "cancellations": cancellations,
        "rating_trend": [
            {"month": month, "rating": ratio(float(sum(vals) / len(vals)), 1, 2)}
            for month, vals in sorted(ratings.items())
        ],
        "response_time_minutes": minutes,
        "response_rate": rate,
        "days": days,
    }


def _workflow_avg_ms(events: list[dict], *, start_type: str, members: set[str], end_types: set[str]) -> Optional[int]:
    grouped: dict[str, list[datetime]] = defaultdict(list)
    started: set[str] = set()
    ended: set[str] = set()
    for event in events:
        kind = event.get("event_type")
        trace = event.get("trace_id")
        ts = event.get("timestamp")
        if kind not in members or not trace or not isinstance(ts, datetime):
            continue
        grouped[trace].append(ts)
        if kind == start_type:
            started.add(trace)
        if kind in end_types:
            ended.add(trace)
    samples = []
    for trace, stamps in grouped.items():
        if trace not in started or trace not in ended or len(stamps) < 2:
            continue
        samples.append(int((max(stamps) - min(stamps)).total_seconds() * 1000))
    if not samples:
        return None
    return int(round(sum(samples) / len(samples)))


def platform_dashboard(events: list[dict], logs: list[dict], dlq: list[dict], *, minutes: int) -> dict:
    by_topic: dict[str, int] = defaultdict(int)
    for event in events:
        by_topic[event.get("event_type") or "unknown"] += 1
    error_count = sum(1 for event in events if event.get("status") == "error")
    error_count += sum(1 for event in logs if event.get("status") == "error")
    dead = len(dlq)
    rejected = sum(1 for record in dlq if record.get("error_code") == "ENVELOPE_INVALID")
    retries = 0
    for record in dlq:
        attempts = record.get("attempts")
        if isinstance(attempts, int) and attempts > 1:
            retries += attempts - 1
    seconds = max(minutes * 60, 1)
    booking_members = {"booking.requested", *TERMINAL_BOOKING}
    ai_members = {e.get("event_type") for e in events if str(e.get("event_type", "")).startswith(("ai.", "debate."))}
    return {
        "events_by_topic": [{"topic": topic, "count": by_topic[topic]} for topic in sorted(by_topic)],
        "throughput_per_sec": f"{(len(events) / seconds):.1f}",
        "error_count": error_count,
        "retry_count": retries,
        "dead_letter_count": dead,
        "rejected_envelope_count": rejected,
        "avg_workflow_latency_ms": {
            "booking": _workflow_avg_ms(
                events, start_type="booking.requested", members=booking_members, end_types=set(TERMINAL_BOOKING),
            ),
            "ai_debate": _workflow_avg_ms(
                events, start_type="ai.requests", members=ai_members or {"ai.requests", "ai.results"},
                end_types={"ai.results"},
            ),
        },
        "minutes": minutes,
    }


def _task_id(event: dict) -> Optional[str]:
    payload = _payload(event)
    if payload.get("task_id"):
        return str(payload["task_id"])
    entity = event.get("entity") or {}
    if entity.get("entity_type") == "ai_task" and entity.get("entity_id"):
        return str(entity["entity_id"])
    return None


def _vote(event: dict) -> Optional[str]:
    payload = _payload(event)
    vote = payload.get("vote")
    if isinstance(vote, dict) and vote.get("choice") in ("keep", "switch", "abstain"):
        return vote["choice"]
    return None


def benchmark_scores(doc: Optional[dict]) -> tuple[Optional[str], Optional[str]]:
    if not doc:
        return None, None
    sources = [doc, doc.get("benchmark") or {}, doc.get("metrics") or {}]
    for source in sources:
        if not isinstance(source, dict):
            continue
        precision, recall = source.get("precision_at_10"), source.get("recall_at_10")
        if precision is None and recall is None:
            continue
        def show(value: Any) -> Optional[str]:
            if value is None:
                return None
            try:
                return ratio(float(Decimal(str(value))), 1, 2)
            except (InvalidOperation, ValueError):
                return str(value)
        return show(precision), show(recall)
    return None, None


def ai_dashboard(events: list[dict], benchmark: Optional[dict], *, days: int) -> dict:
    task_ids = {_task_id(e) for e in events if e.get("event_type") == "ai.requests"}
    task_ids.discard(None)
    if not task_ids:
        task_ids = {_task_id(e) for e in events if e.get("event_type") == "ai.results"}
        task_ids.discard(None)
    sizes = []
    challenges = 0
    votes = {"keep": 0, "switch": 0, "abstain": 0}
    approvals = {"approved": 0, "edited": 0, "rejected": 0}
    dissent_tasks = 0
    result_tasks = 0
    starts: dict[str, datetime] = {}
    for event in events:
        if event.get("event_type") == "ai.requests" and isinstance(event.get("timestamp"), datetime):
            trace = event.get("trace_id")
            if trace and (trace not in starts or event["timestamp"] < starts[trace]):
                starts[trace] = event["timestamp"]
    timeline = []
    for event in events:
        kind = event.get("event_type")
        payload = _payload(event)
        if kind == "debate.round.1":
            disagreement = payload.get("disagreement")
            size = disagreement.get("size") if isinstance(disagreement, dict) else None
            if size is not None:
                try:
                    sizes.append(float(size))
                except (TypeError, ValueError):
                    pass
            found = payload.get("challenges")
            challenges += len(found) if isinstance(found, list) else 1
        elif kind == "debate.round.2":
            choice = _vote(event)
            if choice:
                votes[choice] += 1
        elif kind == "ai.results":
            result_tasks += 1
            if payload.get("consensus") is False:
                dissent_tasks += 1
        elif kind == "ai.decisions" and payload.get("decision") in approvals:
            approvals[payload["decision"]] += 1
        if str(kind).startswith("debate.round.") and isinstance(event.get("timestamp"), datetime):
            trace = event.get("trace_id")
            start = starts.get(trace)
            ms = int((event["timestamp"] - start).total_seconds() * 1000) if start else 0
            round_no = kind.rsplit(".", 1)[-1]
            timeline.append({
                "trace_id": trace,
                "agent": payload.get("agent"),
                "round": int(round_no) if str(round_no).isdigit() else round_no,
                "ms_from_start": ms,
                "timestamp": event["timestamp"],
            })
    timeline.sort(key=lambda item: item["timestamp"])
    for item in timeline:
        item.pop("timestamp", None)
    precision, recall = benchmark_scores(benchmark)
    return {
        "tasks": len(task_ids),
        "publication_timeline": timeline[-50:],
        "avg_disagreement_size": ratio(sum(sizes) / len(sizes), 1, 2) if sizes else None,
        "challenge_count": challenges,
        "votes": votes,
        "dissent_rate": ratio(dissent_tasks, result_tasks, 2) if result_tasks else None,
        "precision_at_10": precision,
        "recall_at_10": recall,
        "approval_categories": approvals,
        "days": days,
    }


def trace_timeline(events: list[dict], logs: list[dict]) -> Optional[dict]:
    rows = list(events) + list(logs)
    if not rows:
        return None
    rows.sort(key=lambda e: (e.get("timestamp") or datetime.min.replace(tzinfo=timezone.utc), e.get("event_id", "")))
    steps = []
    for event in rows:
        ts = event.get("timestamp")
        step = {
            "timestamp": ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(ts, datetime) else None,
            "service": event.get("service") or event.get("source_service"),
            "event_type": event.get("event_type"),
            "status": event.get("status") or "ok",
            "latency_ms": event.get("latency_ms"),
        }
        if event.get("kafka"):
            step["kafka"] = event["kafka"]
        steps.append(step)
    stamps = [e["timestamp"] for e in rows if isinstance(e.get("timestamp"), datetime)]
    duration = int((max(stamps) - min(stamps)).total_seconds() * 1000) if len(stamps) >= 2 else 0
    return {"trace_id": rows[0].get("trace_id"), "steps": steps, "total_duration_ms": duration}
