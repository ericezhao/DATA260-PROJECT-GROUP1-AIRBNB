"""Process-local WebSocket fanout fed by an independent Kafka subscription."""

import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass
from threading import Event
from uuid import UUID

from kafka import KafkaConsumer
from kafka.errors import KafkaError

from app.config import settings
from app.services.deletion import ACTOR, GUEST_REASON, PROPERTY_REASON
from shared.kafka.envelope import EnvelopeValidationError, decode_event

logger = logging.getLogger(__name__)
_TRANSITIONS = {
    "booking.requested": ("processing", None, None),
    "booking.pending": ("pending_host", "processing", None),
    "booking.rejected": ("rejected", "processing", "reason"),
    "booking.approved": ("approved", "pending_host", None),
    "booking.declined": ("declined", "pending_host", "reason"),
    "booking.cancelled": ("cancelled", None, "cancellation_reason"),
}


@dataclass(frozen=True)
class Notification:
    guest_id: int
    host_id: int | None
    property_id: int
    message: dict
    event_id: str


def notification(topic: str, raw: bytes) -> Notification:
    event = decode_event(raw)
    payload = event.payload
    status, previous, reason_field = _TRANSITIONS[topic]
    reservation_id = str(UUID(payload["reservation_id"]))
    UUID(event.trace_id)
    if (event.event_type != topic or event.entity.entity_type != "reservation"
            or event.entity.entity_id != reservation_id):
        raise ValueError("Mismatched Booking notification")
    guest, prop, host = payload["guest_id"], payload["property_id"], payload.get("host_id")
    if any(type(value) is not int or value <= 0 for value in (guest, prop)):
        raise ValueError("Invalid Booking recipient")
    if host is not None and (type(host) is not int or host <= 0):
        raise ValueError("Invalid Booking host")
    reason = payload.get(reason_field) if reason_field else None
    if reason is not None and not isinstance(reason, str):
        raise ValueError("Invalid Booking reason")
    if topic == "booking.cancelled":
        previous = payload.get("previous_status")
        processing_cleanup = (
            previous == "processing" and event.source_service == "booking-worker"
            and event.actor_id == ACTOR and reason in {GUEST_REASON, PROPERTY_REASON}
        )
        if previous not in {"pending_host", "approved"} and not processing_cleanup:
            raise ValueError("Invalid cancellation transition")
        if reason == "hold_expired" and event.actor_id in {"service:booking-worker", "system:booking-worker"}:
            if previous != "pending_host":
                raise ValueError("Invalid expiration transition")
            status = "expired"
    return Notification(guest, host, prop, {
        "type": "reservation_status", "reservation_id": reservation_id, "status": status,
        "previous_status": previous, "reason": reason, "trace_id": event.trace_id,
        "event_timestamp": event.timestamp.isoformat().replace("+00:00", "Z"),
    }, event.event_id)


class NotificationHub:
    def __init__(self):
        self.clients: dict[asyncio.Queue, tuple[str, int]] = {}
        self.recent_cancellations: OrderedDict[str, None] = OrderedDict()
        self.task = None
        self.stop = Event()

    def subscribe(self, role: str, user_id: int) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=32)
        self.clients[queue] = (role, user_id)
        if self.task is None:
            loop = asyncio.get_running_loop()
            self.task = loop.create_task(asyncio.to_thread(self.consume, loop))
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.clients.pop(queue, None)

    def deliver(self, event: Notification) -> None:
        if event.message["status"] == "cancelled":
            if event.event_id in self.recent_cancellations:
                return
            self.recent_cancellations[event.event_id] = None
            if len(self.recent_cancellations) > 4096:
                self.recent_cancellations.popitem(last=False)
        for queue, (role, user_id) in list(self.clients.items()):
            # Rejected events omit host_id by contract. The socket verifies live
            # property ownership before forwarding any host notification.
            if role == "guest" and user_id != event.guest_id:
                continue
            if role == "host" and (
                (event.host_id is not None and event.host_id != user_id)
                or event.message["status"] == "processing"
            ):
                continue
            if queue.full():
                self.unsubscribe(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(event)

    def disconnect_clients(self) -> None:
        for queue in list(self.clients):
            self.unsubscribe(queue)
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)

    def consume(self, loop: asyncio.AbstractEventLoop) -> None:
        while not self.stop.is_set():
            consumer = None
            try:
                # No group offsets or partition sharing. Each API process sees
                # all new records and forwards only to its own connected clients.
                consumer = KafkaConsumer(
                    *_TRANSITIONS, bootstrap_servers=settings.kafka_bootstrap_servers,
                    group_id=None, enable_auto_commit=False, auto_offset_reset="latest",
                    allow_auto_create_topics=False,
                )
                while not self.stop.is_set():
                    for records in consumer.poll(timeout_ms=500).values():
                        for record in records:
                            try:
                                event = notification(record.topic, record.value)
                            except (EnvelopeValidationError, ValueError, TypeError, KeyError, AttributeError):
                                logger.warning("Ignoring invalid Booking notification on %s", record.topic)
                            else:
                                loop.call_soon_threadsafe(self.deliver, event)
            except (KafkaError, OSError):
                logger.warning("Booking notifications cannot reach Kafka")
                loop.call_soon_threadsafe(self.disconnect_clients)
                self.stop.wait(2)
            finally:
                if consumer is not None:
                    consumer.close()

    async def close(self) -> None:
        self.stop.set()
        if self.task is not None:
            await self.task
