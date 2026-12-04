"""Kafka handlers for analytics-ingest and analytics-dlq-monitor.

Domain topics are validated envelopes. Dead-letter topics are the 10-field DLQ
records from shared.kafka.consumer, so they are stored without envelope checks.
"""
from __future__ import annotations

import logging
from typing import Optional

from pymongo.errors import PyMongoError

from app.services.documents import document_from_dlq, document_from_envelope
from shared.kafka.consumer import TransientError
from shared.kafka.envelope import EventEnvelope

logger = logging.getLogger("analytics.workers")

INGEST_GROUP = "analytics-ingest"
DLQ_GROUP = "analytics-dlq-monitor"


def handle_domain_event(
    store,
    event: EventEnvelope,
    *,
    topic: str,
    partition: Optional[int] = None,
    offset: Optional[int] = None,
) -> None:
    kafka = None
    if partition is not None or offset is not None:
        kafka = {"topic": topic, "partition": partition, "offset": offset}
    doc = document_from_envelope(event, origin="kafka", kafka=kafka)
    try:
        inserted = store.insert_event(doc)
    except PyMongoError as exc:
        raise TransientError(str(exc)) from exc
    if not inserted:
        logger.info("duplicate_event idempotency_key=%s", event.idempotency_key)


def handle_dlq_bytes(store, raw: bytes, *, topic: str, partition: Optional[int], offset: Optional[int]) -> None:
    doc = document_from_dlq(raw, topic=topic, partition=partition, offset=offset)
    try:
        inserted = store.insert_dlq(doc)
    except PyMongoError as exc:
        raise TransientError(str(exc)) from exc
    if not inserted:
        logger.info("duplicate_dlq key=%s", doc["idempotency_key"])
