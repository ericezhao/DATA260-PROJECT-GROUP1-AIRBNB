"""Lazy connection factories. Nothing connects until a function is called."""
from functools import lru_cache

from app.config import settings


@lru_cache
def get_mysql_engine():
    from sqlalchemy import create_engine

    return create_engine(settings.mysql_url, pool_pre_ping=True, pool_size=20, max_overflow=20, future=True)


@lru_cache
def get_redis():
    """Redis client with short timeouts so a stopped Redis degrades to X-Cache: BYPASS quickly."""
    import redis

    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password or None,
        decode_responses=True,
        socket_timeout=0.5,
        socket_connect_timeout=0.5,
    )
