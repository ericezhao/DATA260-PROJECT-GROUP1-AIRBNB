"""property-ws-notifier: consumes availability.updated inside the API process and pushes to viewers.

Every API instance must receive every event to reach its own viewers. With one API process (this
project) the documented group name is used as is; to run several instances, give each its own group
(PROPERTY_WS_GROUP_SUFFIX), because members of one group split the partitions between them.
"""
import logging
import os
import threading

from app.config import settings
from app.realtime.hub import hub
from shared.kafka.consumer import run_consumer
from shared.kafka.topics import AVAILABILITY_UPDATED

logger = logging.getLogger("property_service.ws")
GROUP = "property-ws-notifier"


class Notifier:
    def __init__(self) -> None:
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        group = GROUP + os.environ.get("PROPERTY_WS_GROUP_SUFFIX", "")
        self.thread = threading.Thread(
            target=self._run, name=group, daemon=True, args=(group,))
        self.thread.start()

    def _run(self, group: str) -> None:
        try:
            run_consumer([AVAILABILITY_UPDATED], group, hub.push_from_thread,
                         bootstrap_servers=settings.kafka_bootstrap_servers,
                         client_id=f"property-service-{group}", stop_event=self.stop)
        except Exception as exc:  # noqa: BLE001 - Kafka down at start: the API keeps serving
            logger.warning("ws_notifier_stopped error=%s", exc)

    def shutdown(self) -> None:
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
