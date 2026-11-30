"""Cache invalidation (API doc 7 and 19: per-key delete for detail, global search epoch).

Called AFTER the MySQL commit. Order per listing: INCR property_inval:{id} first (a reader that loaded the
old row before the commit can then no longer write it back, see PropertyCache.set_json_if_unchanged), then
DEL property:{id}, DEL availability:{id}:*, INCR search_epoch. Bumping search_epoch makes every existing
search:{old_epoch}:* key unreachable at O(1) cost; the orphans expire by their TTL.

Redis down: the listing is remembered in this process and the invalidation is replayed, plus one more
search_epoch bump, as soon as Redis answers again (checked before each Redis call, so the first
read after the outage already sees the invalidation). Reads meanwhile use MySQL with X-Cache: BYPASS.
A process that restarts while Redis is down loses that memory, so the API and the worker both call
flush_on_startup(): it deletes property:* and availability:* and bumps search_epoch (or remembers to do so).
"""
import logging
import threading

from app.cache import redis_cache
from app.cache.redis_cache import CacheUnavailable, PropertyCache, availability_pattern, detail_key

logger = logging.getLogger("property_service.cache")

_state = threading.Lock()        # guards _pending_ids / _pending_flush
_replaying = threading.Lock()    # one replay at a time; Redis calls made by the replay do not re-enter it
_pending_ids: set[int] = set()
_pending_flush = False


def _invalidate_now(cache: PropertyCache, property_id: int) -> None:
    cache.bump_counter(property_id)
    cache.delete(detail_key(property_id))
    cache.delete_pattern(availability_pattern(property_id))
    cache.bump_search_epoch()


def _invalidate(cache: PropertyCache, property_id: int) -> None:
    try:
        _invalidate_now(cache, property_id)
    except CacheUnavailable:
        with _state:
            _pending_ids.add(property_id)
        logger.warning("invalidation_deferred property_id=%s (replayed when Redis is back)", property_id)


def invalidate_listing(cache: PropertyCache, property_id: int) -> None:
    """Listing fields changed (create/update/delete/rating). availability:{id}:* entries also carry the
    listing status and owner, so they are dropped too."""
    _invalidate(cache, property_id)


def invalidate_availability(cache: PropertyCache, property_id: int) -> None:
    """Availability blocks changed (host update or booking event)."""
    _invalidate(cache, property_id)


def _flush(cache: PropertyCache) -> None:
    cache.delete_pattern("property:*")
    cache.delete_pattern("availability:*")
    cache.bump_search_epoch()


def flush_on_startup(cache: PropertyCache) -> None:
    """Drop every detail and availability entry and start a new search epoch."""
    global _pending_flush
    try:
        _flush(cache)
        logger.info("cache_flushed_on_startup")
    except CacheUnavailable:
        with _state:
            _pending_flush = True
        logger.warning("cache_flush_deferred (Redis unavailable at startup)")


def replay_pending(cache: PropertyCache) -> None:
    """Recovery hook: runs before each Redis call; cheap when nothing is pending."""
    global _pending_flush
    if not (_pending_ids or _pending_flush) or not _replaying.acquire(blocking=False):
        return
    replayed = 0
    try:
        with _state:
            flush, _pending_flush = _pending_flush, False
        if flush:
            try:
                _flush(cache)
            except CacheUnavailable:
                with _state:
                    _pending_flush = True
                return
        while True:
            with _state:
                if not _pending_ids:
                    break
                pid = _pending_ids.pop()
            try:
                _invalidate_now(cache, pid)
                replayed += 1
            except CacheUnavailable:
                with _state:
                    _pending_ids.add(pid)
                return
        try:
            cache.bump_search_epoch()       # one more, for search pages cached by a stale reader meanwhile
        except CacheUnavailable:
            return
        logger.info("invalidations_replayed listings=%s flushed=%s", replayed, flush)
    finally:
        _replaying.release()


def pending() -> tuple[set[int], bool]:
    """Snapshot for tests and logs."""
    with _state:
        return set(_pending_ids), _pending_flush


def clear_pending() -> None:
    global _pending_flush
    with _state:
        _pending_ids.clear()
        _pending_flush = False


redis_cache.set_recovery_hook(replay_pending)
