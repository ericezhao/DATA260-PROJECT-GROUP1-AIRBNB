"""Kafka consumer-group lag for the platform dashboard.

Returns [] when the broker cannot be reached. The rest of the dashboard is
still computed from MongoDB.
"""
from __future__ import annotations

import logging

logger = logging.getLogger("analytics.lag")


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
            end = consumer.end_offsets(list(offsets.keys()))
            for tp, meta in offsets.items():
                committed = getattr(meta, "offset", None)
                if committed is None or committed < 0:
                    continue
                high = end.get(tp, committed)
                rows.append({"group": group_id, "topic": tp.topic, "lag": max(0, int(high) - int(committed))})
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
