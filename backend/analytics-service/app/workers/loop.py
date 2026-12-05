"""Consumer loops. Domain messages go through the shared validator. DLQ messages do not."""
from __future__ import annotations

import json
import logging
import threading
from typing import Optional

from kafka import KafkaConsumer, OffsetAndMetadata, TopicPartition

from app.workers.handlers import handle_dlq_bytes, handle_domain_event
from shared.kafka.consumer import process_message
from shared.kafka.producer import MAX_RECORD_BYTES, EnvelopeProducer

logger = logging.getLogger("analytics.workers")


def _trace_id(raw: bytes) -> str | None:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    trace_id = data.get("trace_id") if isinstance(data, dict) else None
    return trace_id if isinstance(trace_id, str) and trace_id else None


def _commit(consumer, msg) -> None:
    try:
        meta = OffsetAndMetadata(msg.offset + 1, None, -1)
    except TypeError:
        meta = OffsetAndMetadata(msg.offset + 1, None)
    consumer.commit({TopicPartition(msg.topic, msg.partition): meta})


def run_ingest(topics: list[str], group_id: str, store, *, bootstrap_servers: str, stop_event: threading.Event) -> None:
    consumer = KafkaConsumer(
        *topics, bootstrap_servers=bootstrap_servers, client_id=f"analytics-{group_id}",
        group_id=group_id, enable_auto_commit=False, auto_offset_reset="earliest",
        max_partition_fetch_bytes=MAX_RECORD_BYTES,
    )
    producer = EnvelopeProducer(bootstrap_servers, client_id=f"analytics-{group_id}-dlq")

    def send_to_dlq(topic: str, value: bytes, headers: list[tuple[str, bytes]]):
        producer.publish_raw(topic, value, headers)

    try:
        while not stop_event.is_set():
            batches = consumer.poll(timeout_ms=1000)
            for tp, messages in batches.items():
                for msg in messages:
                    if stop_event.is_set():
                        break

                    def handler(event, message=msg):
                        handle_domain_event(
                            store, event, topic=message.topic, partition=message.partition, offset=message.offset,
                        )

                    status, event = process_message(
                        msg.topic, msg.value, handler, send_to_dlq,
                        partition=msg.partition, offset=msg.offset, consumer_group=group_id,
                    )
                    _commit(consumer, msg)
                    logger.info(
                        "ingested topic=%s offset=%s status=%s trace_id=%s",
                        msg.topic, msg.offset, status,
                        event.trace_id if event else _trace_id(msg.value),
                    )
    finally:
        consumer.close()
        producer.close()


def run_dlq(topics: list[str], group_id: str, store, *, bootstrap_servers: str, stop_event: threading.Event) -> None:
    consumer = KafkaConsumer(
        *topics, bootstrap_servers=bootstrap_servers, client_id=f"analytics-{group_id}",
        group_id=group_id, enable_auto_commit=False, auto_offset_reset="earliest",
        max_partition_fetch_bytes=MAX_RECORD_BYTES,
    )
    try:
        while not stop_event.is_set():
            batches = consumer.poll(timeout_ms=1000)
            for _tp, messages in batches.items():
                for msg in messages:
                    if stop_event.is_set():
                        break
                    handle_dlq_bytes(store, msg.value, topic=msg.topic, partition=msg.partition, offset=msg.offset)
                    _commit(consumer, msg)
    finally:
        consumer.close()
