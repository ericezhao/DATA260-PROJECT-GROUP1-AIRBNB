#backend/ai-service/app/services/recommendation_cache.py
import hashlib
import json
import logging
from redis import Redis
from redis.exceptions import RedisError
from decimal import Decimal
from app.schemas.recommendations import GuestRequirements


def _decimal_key(value: Decimal | None) -> str | None:
    #Represent equivalent values such as 250 and 250.00 the same way
    if value is None:
        return None
    if value == 0:
        return "0"

    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def recommendation_cache_key(
    requirements: GuestRequirements,
    *,
    snapshot_version: str,
    logic_version: str,
) -> str:
    #Build a Redis key for one set of requirements and one data snapshot
    identity = {
        "city": requirements.city.strip().casefold(),
        "check_in": requirements.check_in.isoformat(),
        "check_out": requirements.check_out.isoformat(),
        "guests": requirements.guests,
        "nightly_price_ceiling": _decimal_key(requirements.nightly_price_ceiling),
        "amenities": sorted({
            name.strip().casefold() for name in requirements.amenities
        }),
        "minimum_rating": _decimal_key(requirements.minimum_rating),
        "snapshot_version": snapshot_version,
        "logic_version": logic_version,
    }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"g1:ai:recommendation:v1:{digest}"


logger = logging.getLogger(__name__)

# Keep reusable recommendation data. Votes can contain event IDs from the
# original debate, so they stay in the original task's audit history.
PROPOSAL_FIELDS = (
    "recommended_property",
    "ranked_property_ids",
    "explanation",
    "confidence",
    "limitations",
    "dissent",
    "review_evidence",
    "decision_rule",
    "cache_source_trace_id",
)


def _reusable_proposal(payload: dict) -> dict | None:
    property_id = payload.get("recommended_property")
    ranked = payload.get("ranked_property_ids")

    if (
        not isinstance(property_id, str)
        or not property_id
        or not isinstance(ranked, list)
        or any(not isinstance(item, str) for item in ranked)
        or property_id not in ranked
        or not isinstance(payload.get("explanation"), str)
    ):
        return None

    return {
        **{field: payload[field] for field in PROPOSAL_FIELDS if field in payload},
        "status": "pending_review",
        "authorized": False,
    }


def read_cached_proposal(redis: Redis, key: str) -> dict | None:
    """Return a reusable proposal, or None so the worker runs the debate."""
    try:
        raw = redis.get(key)
    except RedisError as exc:
        logger.warning("Recommendation cache read failed: %s", type(exc).__name__)
        return None

    if raw is None:
        return None

    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None

    return _reusable_proposal(payload) if isinstance(payload, dict) else None


def write_cached_proposal(
    redis: Redis, key: str, payload: dict, *, ttl_seconds: int
) -> bool:
    """Cache a proposal awaiting review for a bounded amount of time."""
    if ttl_seconds <= 0:
        raise ValueError("Cache TTL must be positive.")

    if payload.get("status") != "pending_review" or payload.get("authorized") is not False:
        return False

    proposal = _reusable_proposal(payload)
    if proposal is None:
        return False

    try:
        return bool(redis.set(key, json.dumps(proposal), ex=ttl_seconds))
    except RedisError as exc:
        logger.warning("Recommendation cache write failed: %s", type(exc).__name__)
        return False