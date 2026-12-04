"""Cache-aside helpers over Redis.

Keys (API doc sections 7 and 13):
    property:{property_id}                    detail, TTL 600 s
    search:{epoch}:{sha256 of filters}        search page, TTL 300 s
    availability:{property_id}:{window}       availability read, TTL 300 s
    search_epoch                              global search generation counter
    property_inval:{property_id}              per-listing invalidation counter (detail/availability re-cache guard)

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
COUNTER_TTL_S = 3600   # only has to outlive one read; an expired counter just makes that read skip its cache write

# Write the cache only if the listing's invalidation counter is still the value the reader saw before it
# loaded from MySQL. A write that committed (and invalidated) in between makes this a no-op, so the old row
# is never written back after the invalidation.
SET_IF_UNCHANGED = """
local cur = redis.call('GET', KEYS[1])
if cur == false then cur = '' end
if cur ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[2], ARGV[2], 'EX', tonumber(ARGV[3]))
return 1
"""

_recovery_hook = None


def set_recovery_hook(fn) -> None:
    """fn(cache) runs before every Redis call; it replays invalidations missed while Redis was down and is a
    no-op when nothing is pending. The replay completes only once Redis answers again."""
    global _recovery_hook
    _recovery_hook = fn


class CacheUnavailable(Exception):
    """Redis is down or timed out."""


def detail_key(property_id: int) -> str:
    return f"property:{property_id}"


def availability_key(property_id: int, window: str) -> str:
    return f"availability:{property_id}:{window}"


def availability_pattern(property_id: int) -> str:
    return f"availability:{property_id}:*"


def counter_key(property_id: int) -> str:
    return f"property_inval:{property_id}"


def search_key(epoch: int, digest: str) -> str:
    return f"search:{epoch}:{digest}"


class PropertyCache:
    def __init__(self, client: Any):
        self.r = client

    def _call(self, op: str, fn, *args, **kwargs):
        if _recovery_hook is not None:
            _recovery_hook(self)      # replays missed invalidations first, so this call cannot read a stale entry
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

    def get_json_and_counter(self, key: str, property_id: int) -> tuple[Optional[Any], Optional[str]]:
        """(cached value, invalidation counter) in one round trip; note the counter BEFORE reading MySQL."""
        raw, counter = self._call("mget", self.r.mget, [key, counter_key(property_id)])
        return (None if raw is None else json.loads(raw)), counter

    def set_json_if_unchanged(self, key: str, value: Any, ttl_s: int, property_id: int,
                              counter: Optional[str]) -> bool:
        return bool(self._call("eval", self.r.eval, SET_IF_UNCHANGED, 2, counter_key(property_id), key,
                               counter or "", json.dumps(value, separators=(",", ":")), ttl_s))

    def bump_counter(self, property_id: int) -> None:
        key = counter_key(property_id)
        self._call("incr", self.r.incr, key)
        self._call("expire", self.r.expire, key, COUNTER_TTL_S)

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
