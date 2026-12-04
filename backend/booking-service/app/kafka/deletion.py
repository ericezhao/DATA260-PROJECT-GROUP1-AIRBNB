"""Consume trusted User and Property deletion events."""

from datetime import datetime
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.schemas.reservations import EntityId
from app.services.deletion import (
    GUEST_REASON, PROPERTY_REASON, affected_reservations, cancel_for_deletion, lock_fence, materialize_accepted_requests,
)
from shared.kafka.consumer import PermanentError, TransientError
from shared.kafka.envelope import EventEnvelope
from shared.kafka.topics import GUEST_DELETED, PROPERTY_DELETED
from shared.schemas import StrictModel


class GuestDeleted(StrictModel):
    guest_id: EntityId
    deleted_datetime: str


class PropertyDeleted(StrictModel):
    property_id: EntityId
    host_id: EntityId
    deleted_datetime: str


def validate_deletion(event: EventEnvelope) -> tuple[str, int, int | None, datetime, UUID]:
    try:
        if event.event_type == GUEST_DELETED:
            payload = GuestDeleted.model_validate(event.payload)
            kind, entity_id, host_id = "guest", payload.guest_id, None
            source, actor = "user-service", f"guest:{entity_id}"
        elif event.event_type == PROPERTY_DELETED:
            payload = PropertyDeleted.model_validate(event.payload)
            kind, entity_id, host_id = "property", payload.property_id, payload.host_id
            source, actor = "property-service", f"host:{host_id}"
        else:
            raise ValueError("Unknown deletion topic")
        if (
            event.schema_version != 1 or event.source_service != source or event.actor_id != actor
            or event.entity.entity_type != kind or event.entity.entity_id != str(entity_id)
            or event.idempotency_key != f"{event.event_type}:{entity_id}"
        ):
            raise ValueError("Deletion envelope does not match the payload")
        deleted_at = datetime.strptime(payload.deleted_datetime, "%Y-%m-%dT%H:%M:%SZ")
        return kind, entity_id, host_id, deleted_at, UUID(event.trace_id)
    except (ValidationError, ValueError) as exc:
        raise PermanentError("Invalid deletion payload or producer identity") from exc


class DeletionWorker:
    def __init__(self, sessions: sessionmaker):
        self.sessions = sessions

    def __call__(self, event: EventEnvelope) -> None:
        kind, entity_id, host_id, deleted_at, trace_id = validate_deletion(event)
        try:
            with self.sessions.begin() as session:
                fence = lock_fence(session, kind, entity_id)
                if fence.deleted_at is not None:
                    return
                fence.deleted_at = deleted_at
                fence.host_id = host_id
                materialize_accepted_requests(session, fence)
                for row in affected_reservations(session, fence):
                    cancel_for_deletion(
                        session, row, reason=GUEST_REASON if kind == "guest" else PROPERTY_REASON,
                        trace_id=trace_id, host_id=host_id,
                    )
        except DBAPIError as exc:
            raise TransientError("Booking deletion transaction failed") from exc
