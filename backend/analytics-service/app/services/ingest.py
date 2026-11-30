"""HTTP batch ingest (API design section 11.1)."""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.services.documents import document_from_envelope
from shared.auth import CurrentUser
from shared.errors import AppError
from shared.kafka.envelope import EventEnvelope

MAX_BATCH = 100


def ingest_batch(store: Any, user: CurrentUser, events: list[Any]) -> dict:
    if len(events) > MAX_BATCH:
        raise AppError(
            413, "BATCH_TOO_LARGE", "A batch can contain at most 100 events.",
            fields={"events": "At most 100 events per call."},
        )
    accepted = 0
    rejections = []
    for index, raw in enumerate(events):
        problem = _accept_one(store, user, raw)
        if problem is None:
            accepted += 1
        else:
            code, field = problem
            rejections.append({"index": index, "error_code": code, "field": field})
    return {"accepted": accepted, "rejected": len(rejections), "rejections": rejections}


def _accept_one(store: Any, user: CurrentUser, raw: Any) -> tuple[str, str] | None:
    if not isinstance(raw, dict):
        return "ENVELOPE_INVALID", "_root"
    try:
        event = EventEnvelope.model_validate(raw)
    except ValidationError as exc:
        return "ENVELOPE_INVALID", _first_field(exc)
    if user.role != "service":
        if not event.event_type.startswith("ui."):
            return "EVENT_TYPE_FORBIDDEN", "event_type"
        if event.actor_id != user.actor_id:
            return "ACTOR_MISMATCH", "actor_id"
    doc = document_from_envelope(event, origin="http")
    if event.event_type.startswith("log."):
        store.insert_service_log(doc)
    else:
        store.insert_event(doc)
    return None


def _first_field(exc: ValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "_root"
    loc = errors[0].get("loc") or ()
    return str(loc[-1]) if loc else "_root"
