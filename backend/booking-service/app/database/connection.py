"""Lazy connection factories. Nothing connects until a function is called."""
from functools import lru_cache

from app.config import settings


@lru_cache
def get_mysql_engine():
    from sqlalchemy import create_engine

    return create_engine(settings.mysql_url, pool_pre_ping=True, future=True)


@lru_cache
def get_mongo_db():
    from pymongo import MongoClient

    client = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=3000)
    return client[settings.mongo_database]


@lru_cache
def get_redis():
    import redis

    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password or None,
        decode_responses=True,
    )


@lru_cache
def get_session_factory():
    """Create sessions whose transactions are owned by the calling use case."""
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=get_mysql_engine(), expire_on_commit=False)


@lru_cache
def get_request_intent_session_factory():
    """Independent pool so receipt commits can proceed while HTTP key locks are held."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(settings.mysql_url, pool_pre_ping=True, pool_size=3, max_overflow=2)
    return sessionmaker(bind=engine, expire_on_commit=False)
