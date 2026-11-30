"""Turn a validated envelope or a dead-letter record into a stored document."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from shared.kafka.envelope import EventEnvelope


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_time(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return as_utc(value)
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        return as_utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def document_from_envelope(
    event: EventEnvelope,
    *,
    origin: str,
    kafka: Optional[dict] = None,
) -> dict:
    payload = dict(event.payload or {})
    status = payload.get("status") if payload.get("status") in ("ok", "error") else "ok"
    error = payload.get("error") if status == "error" else None
    latency = payload.get("latency_ms")
    return {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "schema_version": event.schema_version,
        "trace_id": event.trace_id,
        "timestamp": as_utc(event.timestamp),
        "source_service": event.source_service,
        "actor_id": event.actor_id,
        "entity": event.entity.model_dump(),
        "idempotency_key": event.idempotency_key,
        "payload": payload,
        "service": event.source_service,
        "latency_ms": latency if isinstance(latency, (int, float)) else None,
        "status": status,
        "error": error,
        "origin": origin,
        "kafka": kafka,
    }


def document_from_dlq(
    raw: bytes,
    *,
    topic: str,
    partition: Optional[int],
    offset: Optional[int],
) -> dict:
    """Persist one dead-letter record. Unparseable bytes are still stored."""
    parsed: dict[str, Any] = {}
    try:
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            parsed = loaded
    except (ValueError, TypeError):
        parsed = {}
    failed_at = parse_time(parsed.get("failed_at")) or utc_now()
    if offset is None:
        key = f"dlq:{topic}:{partition}:raw:{raw!r}"
    else:
        key = f"dlq:{topic}:{partition}:{offset}"
    return {
        "idempotency_key": key,
        "original_topic": parsed.get("original_topic") or topic.removesuffix(".dlq"),
        "partition": parsed.get("partition", partition),
        "offset": parsed.get("offset", offset),
        "trace_id": parsed.get("trace_id"),
        "error_code": parsed.get("error_code") or "UNPARSEABLE",
        "failure_reason": str(parsed.get("failure_reason") or "Dead-letter record could not be parsed.")[:500],
        "attempts": parsed.get("attempts") if isinstance(parsed.get("attempts"), int) else 1,
        "failed_at": failed_at,
        "consumer_group": parsed.get("consumer_group"),
        "raw_message": raw.decode("utf-8", errors="replace"),
    }
