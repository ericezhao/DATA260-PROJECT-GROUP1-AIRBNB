"""Bind broker delivery to a previously authenticated Booking command."""

import hashlib
import json
from datetime import timezone

from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.models.request_intent import BookingRequestIntent
from shared.kafka.envelope import EventEnvelope


def _digest(event: EventEnvelope) -> str:
    canonical = json.dumps(
        {"actor": event.actor_id, "payload": event.payload, "schema_version": event.schema_version},
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def prepare_request(
    sessions: sessionmaker, event: EventEnvelope, *, host_id: int | None = None,
) -> EventEnvelope:
    """Commit before the broker send, separately from the HTTP processing record."""
    reservation_id = event.entity.entity_id
    digest = _digest(event)
    table = BookingRequestIntent.__table__
    with sessions.begin() as session:
        statement = insert(table).values(
            reservation_id=reservation_id, property_id=event.payload["property_id"], request_digest=digest, host_id=host_id,
            trace_id=event.trace_id, prepared_at=event.timestamp.astimezone(timezone.utc).replace(tzinfo=None),
        )
        session.execute(statement.on_duplicate_key_update(reservation_id=table.c.reservation_id))
        receipt = session.get(BookingRequestIntent, reservation_id)
        if receipt.request_digest != digest:
            raise ValueError("Request identity is already bound to a different command")
        if receipt.host_id is None:
            receipt.host_id = host_id
        return event.model_copy(update={
            "trace_id": receipt.trace_id, "timestamp": receipt.prepared_at.replace(tzinfo=timezone.utc),
        })


def is_authorized(session: Session, event: EventEnvelope) -> bool:
    receipt = session.get(BookingRequestIntent, event.entity.entity_id)
    return bool(
        receipt and receipt.request_digest == _digest(event) and receipt.trace_id == event.trace_id
        and receipt.prepared_at == event.timestamp.astimezone(timezone.utc).replace(tzinfo=None)
    )
