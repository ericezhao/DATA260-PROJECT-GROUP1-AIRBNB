"""Run the property-service consumers:  (from backend/property-service, repo root on PYTHONPATH)

    PYTHONPATH=.:../.. ../../.venv/bin/python -m app.workers

Starts two consumer groups in one process:
  property-availability-sync  booking.pending/approved/declined/cancelled -> availability_blocks mirror,
                              Redis invalidation, availability.updated
  property-rating-sync        review.created -> rating and review_count, Redis invalidation
The property-ws-notifier group runs inside the API process (WebSocket pushes). Stop with Ctrl+C.
"""
import logging
import signal
import threading

from app.cache.invalidation import flush_on_startup
from app.cache.redis_cache import get_cache
from app.config import settings
from app.database.session import session_factory
from app.kafka.producer import get_publisher
from app.workers.handlers import (
    AVAILABILITY_GROUP, AVAILABILITY_TOPICS, RATING_GROUP, RATING_TOPICS, make_handler,
)
from shared.kafka.consumer import run_consumer


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    factory, cache, pub = session_factory(), get_cache(), get_publisher()
    flush_on_startup(cache)   # same as the API: no entry from before this start survives
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    threads = [
        threading.Thread(target=run_consumer, name=group, daemon=True,
                         args=(topics, group, make_handler(factory, group, cache, pub)),
                         kwargs={"bootstrap_servers": settings.kafka_bootstrap_servers,
                                 "client_id": f"property-service-{group}", "stop_event": stop})
        for group, topics in ((AVAILABILITY_GROUP, AVAILABILITY_TOPICS), (RATING_GROUP, RATING_TOPICS))
    ]
    for t in threads:
        t.start()
    logging.getLogger("property_service.workers").info("consumers started: %s", [t.name for t in threads])
    while not stop.is_set() and any(t.is_alive() for t in threads):
        stop.wait(1)
    stop.set()
    for t in threads:
        t.join(timeout=10)


if __name__ == "__main__":
    main()
