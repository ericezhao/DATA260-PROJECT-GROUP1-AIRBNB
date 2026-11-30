"""Cache invalidation (API doc 7 and 19: per-key delete for detail, global search epoch).

Called AFTER the MySQL commit, so a reader can never re-cache the old row once the
write is visible. If Redis is down the calls are skipped: keys expire by TTL
(600 s detail, 300 s search/availability), and reads use MySQL with X-Cache: BYPASS.
Bumping search_epoch makes every existing search:{old_epoch}:* key unreachable at
O(1) cost; the orphans expire by their TTL.
"""
from app.cache.redis_cache import PropertyCache, availability_pattern, detail_key, safe


def invalidate_listing(cache: PropertyCache, property_id: int) -> None:
    """Listing fields changed (create/update/delete/rating). availability:{id}:* entries also carry the
    listing status and owner, so they are dropped too."""
    safe(cache.delete, detail_key(property_id))
    safe(cache.delete_pattern, availability_pattern(property_id))
    safe(cache.bump_search_epoch)


def invalidate_availability(cache: PropertyCache, property_id: int) -> None:
    """Availability blocks changed (host update or booking event)."""
    safe(cache.delete, detail_key(property_id))
    safe(cache.delete_pattern, availability_pattern(property_id))
    safe(cache.bump_search_epoch)
