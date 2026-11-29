"""Cache-aside helpers over Redis.

Keys (API doc sections 7 and 13):
    property:{property_id}                    detail, TTL 600 s
    search:{epoch}:{sha256 of filters}        search page, TTL 300 s
    availability:{property_id}:{window}       availability read, TTL 300 s
    search_epoch                              global search generation counter

Every operation raises CacheUnavailable when Redis cannot be reached, so callers can
serve from MySQL and report X-Cache: BYPASS.
"""
import json
import logging
from typing import Any, Optional

from app.database.connection import get_redis

logger = logging.getLogger("property_service.cache")

HIT, MISS, BYPASS = "HIT", "MISS", "BYPASS"
SEARCH_EPOCH_KEY = "search_epoch"


class CacheUnavailable(Exception):
    """Redis is down or timed out."""


def detail_key(property_id: int) -> str:
    return f"property:{property_id}"


def availability_key(property_id: int, window: str) -> str:
    return f"availability:{property_id}:{window}"


def availability_pattern(property_id: int) -> str:
    return f"availability:{property_id}:*"


def search_key(epoch: int, digest: str) -> str:
    return f"search:{epoch}:{digest}"


class PropertyCache:
    def __init__(self, client: Any):
        self.r = client

    def _call(self, op: str, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - any redis/socket error means "cache unavailable"
            logger.warning("redis_unavailable op=%s error=%s", op, exc)
            raise CacheUnavailable(str(exc)) from exc

    def get_json(self, key: str) -> Optional[Any]:
        raw = self._call("get", self.r.get, key)
        return None if raw is None else json.loads(raw)

    def set_json(self, key: str, value: Any, ttl_s: int) -> None:
        self._call("set", self.r.set, key, json.dumps(value, separators=(",", ":")), ex=ttl_s)

    def delete(self, *keys: str) -> int:
        return int(self._call("delete", self.r.delete, *keys)) if keys else 0

    def delete_pattern(self, pattern: str) -> int:
        keys = list(self._call("scan", lambda: list(self.r.scan_iter(match=pattern, count=500))))
        return self.delete(*keys) if keys else 0

    def search_epoch(self) -> int:
        raw = self._call("get", self.r.get, SEARCH_EPOCH_KEY)
        return int(raw) if raw is not None else 0

    def bump_search_epoch(self) -> int:
        return int(self._call("incr", self.r.incr, SEARCH_EPOCH_KEY))


def get_cache() -> PropertyCache:
    """FastAPI dependency. Tests override it with an in-memory fake."""
    return PropertyCache(get_redis())


def safe(fn, *args, **kwargs):
    """Run a cache write/invalidation; log and swallow CacheUnavailable (the TTL bounds staleness)."""
    try:
        return fn(*args, **kwargs)
    except CacheUnavailable:
        return None
