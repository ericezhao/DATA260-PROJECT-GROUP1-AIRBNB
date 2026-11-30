"""Run analytics consumers. From backend/analytics-service, with the repo root on PYTHONPATH:

    PYTHONPATH=.:../.. ../../.venv/bin/python -m app.workers

Starts two groups:
  analytics-ingest        every domain topic -> MongoDB event_log
  analytics-dlq-monitor   every <topic>.dlq  -> MongoDB dlq_records
Stop with Ctrl+C. The process retries if Kafka is down.
"""
import logging
import signal
import threading

from app.config import settings
from app.kafka.topics import DLQ_TOPICS, INGEST_TOPICS
from app.store import mongo_store
from app.workers.handlers import DLQ_GROUP, INGEST_GROUP
from app.workers.loop import run_dlq, run_ingest


def _supervise(name: str, fn, stop: threading.Event) -> None:
    log = logging.getLogger("analytics.workers")
    while not stop.is_set():
        try:
            fn()
        except Exception:
            log.exception("consumer %s stopped; retrying in 5s", name)
            stop.wait(5)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    store = mongo_store()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    threads = [
        threading.Thread(
            target=_supervise, name=INGEST_GROUP, daemon=True,
            args=(INGEST_GROUP, lambda: run_ingest(
                INGEST_TOPICS, INGEST_GROUP, store,
                bootstrap_servers=settings.kafka_bootstrap_servers, stop_event=stop,
            ), stop),
        ),
        threading.Thread(
            target=_supervise, name=DLQ_GROUP, daemon=True,
            args=(DLQ_GROUP, lambda: run_dlq(
                DLQ_TOPICS, DLQ_GROUP, store,
                bootstrap_servers=settings.kafka_bootstrap_servers, stop_event=stop,
            ), stop),
        ),
    ]
    for thread in threads:
        thread.start()
    logging.getLogger("analytics.workers").info("consumers started: %s", [t.name for t in threads])
    while not stop.is_set() and any(t.is_alive() for t in threads):
        stop.wait(1)
    stop.set()
    for thread in threads:
        thread.join(timeout=10)


if __name__ == "__main__":
    main()
