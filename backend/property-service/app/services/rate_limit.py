"""Per-user rate limit for the /api/v1 routes (API doc 2.6): 100 requests per minute per user.

Fixed one-minute window in Redis keyed by the token's actor (sub, e.g. "guest:1001"):
    INCR ratelimit:{actor}:{unix_minute}   (EXPIRE 60 s on the first hit)
Over the limit -> 429 RATE_LIMITED in the shared error format, fields.retry_after_seconds.
Requests without a valid token are not counted (the route's auth returns 401).
Redis unavailable -> the request is allowed (fail open; logged).
PROPERTY_RATE_LIMIT_PER_MINUTE=0 disables the limit (used for load experiments).
Media, health and WebSocket routes are not behind this dependency.
"""
import logging
import time
from typing import Any, Optional

from fastapi import Depends, Request

from app.config import settings
from app.database.connection import get_redis
from shared.auth import decode_access_token
from shared.errors import AppError

logger = logging.getLogger("property_service.rate_limit")
WINDOW_S = 60


class RateLimiter:
    def __init__(self, client: Any, limit: int):
        self.r, self.limit = client, limit

    def hit(self, actor: str, now: Optional[float] = None) -> None:
        if self.limit <= 0:
            return
        now = time.time() if now is None else now
        window = int(now // WINDOW_S)
        key = f"ratelimit:{actor}:{window}"
        try:
            count = int(self.r.incr(key))
            if count == 1:
                self.r.expire(key, WINDOW_S)
        except Exception as exc:  # noqa: BLE001 - Redis down: never block requests
            logger.warning("rate_limit_unavailable actor=%s error=%s", actor, exc)
            return
        if count > self.limit:
            retry = int((window + 1) * WINDOW_S - now) + 1
            raise AppError(429, "RATE_LIMITED", f"Too many requests: at most {self.limit} per minute. "
                           "Please wait and try again.", fields={"retry_after_seconds": retry})


def get_rate_limiter() -> RateLimiter:
    """FastAPI dependency. Tests override it."""
    return RateLimiter(get_redis(), settings.rate_limit_per_minute)


def enforce_rate_limit(request: Request, limiter: RateLimiter = Depends(get_rate_limiter)) -> None:
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return
    try:
        user = decode_access_token(auth.split(" ", 1)[1].strip())
    except AppError:
        return                      # invalid token: the route's auth dependency answers 401
    limiter.hit(user.actor_id)
