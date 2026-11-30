"""Kafka consumer-group lag for the platform dashboard.

Returns [] when the broker cannot be reached. The rest of the dashboard is
still computed from MongoDB.
"""
from __future__ import annotations

import logging

logger = logging.getLogger("analytics.lag")


def _end_offsets(consumer, partitions: list) -> dict:
    """End offsets for the partitions the broker can describe.

    kafka-python's end_offsets raises KeyError for the whole call when any
    requested partition is missing from the response. Ask again one partition
    at a time and keep the ones that succeed.
    """
    try:
        return consumer.end_offsets(partitions)
    except KeyError:
        logger.warning("end_offsets failed for %s partitions; retrying one by one", len(partitions))
        found = {}
        for tp in partitions:
            try:
                found.update(consumer.end_offsets([tp]))
            except KeyError:
                logger.warning("end_offset unavailable topic=%s partition=%s", getattr(tp, "topic", None), getattr(tp, "partition", None))
        return found


def lag_rows(group_id: str, offsets: dict, end: dict) -> list[dict]:
    rows = []
    for tp, meta in offsets.items():
        committed = getattr(meta, "offset", None)
        if committed is None or committed < 0:
            continue
        high = end.get(tp)
        if high is None:
            continue
        rows.append({"group": group_id, "topic": tp.topic, "lag": max(0, int(high) - int(committed))})
    return rows


def read_consumer_lag(bootstrap_servers: str, timeout_ms: int = 800) -> list[dict]:
    from kafka import KafkaAdminClient, KafkaConsumer

    admin = KafkaAdminClient(
        bootstrap_servers=bootstrap_servers,
        client_id="analytics-lag",
        request_timeout_ms=timeout_ms,
        api_version_auto_timeout_ms=timeout_ms,
    )
    consumer = None
    try:
        listed = admin.list_consumer_groups()
        group_ids = [item[0] if isinstance(item, tuple) else item for item in listed]
        if not group_ids:
            return []
        consumer = KafkaConsumer(
            bootstrap_servers=bootstrap_servers,
            client_id="analytics-lag-end",
            request_timeout_ms=timeout_ms,
            api_version_auto_timeout_ms=timeout_ms,
        )
        rows = []
        for group_id in group_ids:
            offsets = admin.list_consumer_group_offsets(group_id) or {}
            if not offsets:
                continue
            # end_offsets raises KeyError when the broker omits a partition
            # (deleted topic, unknown leader). One missing partition must not
            # drop lag for the partitions that did answer.
            end = _end_offsets(consumer, list(offsets.keys()))
            rows.extend(lag_rows(group_id, offsets, end))
        return rows
    finally:
        if consumer is not None:
            consumer.close()
        admin.close()


def safe_consumer_lag(bootstrap_servers: str) -> list[dict]:
    try:
        return read_consumer_lag(bootstrap_servers)
    except Exception as exc:  # noqa: BLE001 - dashboard must still render
        logger.warning("consumer_lag_unavailable error=%s", exc)
        return []
