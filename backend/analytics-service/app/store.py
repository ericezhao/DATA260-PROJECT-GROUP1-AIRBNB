"""Event storage for dashboards.

MongoEventStore is what the service runs against. MemoryEventStore is the same
contract for tests, so dashboard numbers are checked without a broker or database.
"""
from __future__ import annotations

import copy
import threading
from datetime import datetime
from typing import Any, Optional

from pymongo.errors import DuplicateKeyError


def _copy(doc: dict) -> dict:
    return copy.deepcopy(doc)


class MemoryEventStore:
    def __init__(self):
        self._lock = threading.Lock()
        self.events: list[dict] = []
        self.logs: list[dict] = []
        self.dlq: list[dict] = []
        self._event_keys: set[str] = set()
        self._log_keys: set[str] = set()
        self._dlq_keys: set[str] = set()
        self.benchmark: Optional[dict] = None

    def insert_event(self, doc: dict) -> bool:
        with self._lock:
            key = doc["idempotency_key"]
            if key in self._event_keys:
                return False
            self._event_keys.add(key)
            self.events.append(_copy(doc))
            return True

    def insert_service_log(self, doc: dict) -> bool:
        with self._lock:
            key = doc["idempotency_key"]
            if key in self._log_keys:
                return False
            self._log_keys.add(key)
            self.logs.append(_copy(doc))
            return True

    def insert_dlq(self, doc: dict) -> bool:
        with self._lock:
            key = doc["idempotency_key"]
            if key in self._dlq_keys:
                return False
            self._dlq_keys.add(key)
            self.dlq.append(_copy(doc))
            return True

    def find_events(
        self,
        *,
        event_types: Optional[list[str]] = None,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        trace_id: Optional[str] = None,
    ) -> list[dict]:
        with self._lock:
            rows = [_copy(d) for d in self.events]
        return _filter(rows, event_types=event_types, since=since, until=until, trace_id=trace_id)

    def find_service_logs(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        trace_id: Optional[str] = None,
    ) -> list[dict]:
        with self._lock:
            rows = [_copy(d) for d in self.logs]
        return _filter(rows, since=since, until=until, trace_id=trace_id, time_field="timestamp")

    def find_dlq(self, *, since: Optional[datetime] = None, until: Optional[datetime] = None) -> list[dict]:
        with self._lock:
            rows = [_copy(d) for d in self.dlq]
        return _filter(rows, since=since, until=until, time_field="failed_at")

    def latest_benchmark(self) -> Optional[dict]:
        return _copy(self.benchmark) if self.benchmark else None


def _filter(
    rows: list[dict],
    *,
    event_types: Optional[list[str]] = None,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    trace_id: Optional[str] = None,
    time_field: str = "timestamp",
) -> list[dict]:
    out = []
    for doc in rows:
        if event_types is not None and doc.get("event_type") not in event_types:
            continue
        if trace_id is not None and doc.get("trace_id") != trace_id:
            continue
        ts = doc.get(time_field)
        if since is not None and isinstance(ts, datetime) and ts < since:
            continue
        if until is not None and isinstance(ts, datetime) and ts > until:
            continue
        out.append(doc)
    return out


class MongoEventStore:
    def __init__(self, db: Any):
        self.db = db

    def ensure_indexes(self) -> None:
        self.db.event_log.create_index([("trace_id", 1), ("timestamp", 1)], name="trace_timestamp")
        self.db.event_log.create_index([("event_type", 1), ("timestamp", 1)], name="type_timestamp")
        self.db.event_log.create_index("idempotency_key", unique=True, name="uniq_idempotency_key")
        self.db.service_logs.create_index([("trace_id", 1), ("timestamp", 1)], name="trace_timestamp")
        self.db.service_logs.create_index("idempotency_key", unique=True, name="uniq_idempotency_key")
        self.db.dlq_records.create_index([("failed_at", 1)], name="failed_at")
        self.db.dlq_records.create_index(
            [("original_topic", 1), ("partition", 1), ("offset", 1)],
            unique=True, name="uniq_dlq_offset",
        )
        self.db.rollups.create_index([("rollup_key", 1)], unique=True, name="uniq_rollup_key")
        self.db.analytics_processed_events.create_index(
            [("consumer_group", 1), ("idempotency_key", 1)],
            unique=True, name="uniq_consumer_group_idempotency_key",
        )

    def insert_event(self, doc: dict) -> bool:
        return _insert(self.db.event_log, doc)

    def insert_service_log(self, doc: dict) -> bool:
        return _insert(self.db.service_logs, doc)

    def insert_dlq(self, doc: dict) -> bool:
        return _insert(self.db.dlq_records, doc)

    def find_events(
        self,
        *,
        event_types: Optional[list[str]] = None,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        trace_id: Optional[str] = None,
    ) -> list[dict]:
        return _mongo_find(
            self.db.event_log, event_types=event_types, since=since, until=until, trace_id=trace_id,
        )

    def find_service_logs(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        trace_id: Optional[str] = None,
    ) -> list[dict]:
        return _mongo_find(self.db.service_logs, since=since, until=until, trace_id=trace_id)

    def find_dlq(self, *, since: Optional[datetime] = None, until: Optional[datetime] = None) -> list[dict]:
        return _mongo_find(self.db.dlq_records, since=since, until=until, time_field="failed_at")

    def latest_benchmark(self) -> Optional[dict]:
        # Angela owns benchmark_runs. Read it when it exists; dashboards stay empty otherwise.
        doc = self.db.benchmark_runs.find_one(sort=[("created_at", -1), ("_id", -1)])
        if not doc:
            return None
        doc.pop("_id", None)
        return doc


def _insert(collection: Any, doc: dict) -> bool:
    try:
        collection.insert_one(_copy(doc))
        return True
    except DuplicateKeyError:
        return False


def _mongo_find(
    collection: Any,
    *,
    event_types: Optional[list[str]] = None,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    trace_id: Optional[str] = None,
    time_field: str = "timestamp",
) -> list[dict]:
    query: dict[str, Any] = {}
    if event_types is not None:
        query["event_type"] = {"$in": event_types}
    if trace_id is not None:
        query["trace_id"] = trace_id
    span: dict[str, Any] = {}
    if since is not None:
        span["$gte"] = since
    if until is not None:
        span["$lte"] = until
    if span:
        query[time_field] = span
    rows = []
    for doc in collection.find(query):
        doc.pop("_id", None)
        rows.append(doc)
    return rows


_mongo: Optional[MongoEventStore] = None
_mongo_lock = threading.Lock()


def mongo_store() -> MongoEventStore:
    global _mongo
    if _mongo is None:
        with _mongo_lock:
            if _mongo is None:
                from app.database.connection import get_mongo_db

                store = MongoEventStore(get_mongo_db())
                store.ensure_indexes()
                _mongo = store
    return _mongo
