"""In-process registry of WebSocket viewers per property, and the availability_changed message.

The property-ws-notifier consumer runs in a background thread; it hands messages to the
event loop with run_coroutine_threadsafe, and the loop sends them to every viewer of that property.
"""
import asyncio
import json
import logging
from typing import Optional

from fastapi import WebSocket

from shared.kafka.envelope import EventEnvelope

logger = logging.getLogger("property_service.ws")


def availability_message(event: EventEnvelope) -> tuple[int, dict]:
    p = event.payload
    pid = int(p["property_id"])
    return pid, {
        "type": "availability_changed",
        "property_id": pid,
        "availability_version": p["availability_version"],
        "unavailable_ranges": [{"start_date": r["start_date"], "end_date": r["end_date"], "status": "unavailable"}
                               for r in p.get("unavailable_ranges", [])],
        "trace_id": event.trace_id,
        "event_timestamp": event.timestamp.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
    }


class AvailabilityHub:
    def __init__(self) -> None:
        self._viewers: dict[int, set[WebSocket]] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    def add(self, property_id: int, ws: WebSocket) -> None:
        self._viewers.setdefault(property_id, set()).add(ws)

    def remove(self, property_id: int, ws: WebSocket) -> None:
        viewers = self._viewers.get(property_id)
        if viewers is not None:
            viewers.discard(ws)
            if not viewers:
                self._viewers.pop(property_id, None)

    def viewer_count(self, property_id: int) -> int:
        return len(self._viewers.get(property_id, ()))

    async def broadcast(self, property_id: int, message: dict) -> int:
        text = json.dumps(message)
        sent = 0
        for ws in list(self._viewers.get(property_id, ())):
            try:
                await ws.send_text(text)
                sent += 1
            except Exception:  # noqa: BLE001 - viewer went away
                self.remove(property_id, ws)
        return sent

    def push_from_thread(self, event: EventEnvelope) -> None:
        """Called by the notifier consumer thread for every availability.updated event."""
        property_id, message = availability_message(event)
        if self.loop is None or self.viewer_count(property_id) == 0:
            return
        fut = asyncio.run_coroutine_threadsafe(self.broadcast(property_id, message), self.loop)
        try:
            sent = fut.result(timeout=5)
            logger.info("availability_pushed property_id=%s version=%s viewers=%s trace_id=%s",
                        property_id, message["availability_version"], sent, event.trace_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("availability_push_failed property_id=%s error=%s", property_id, exc)


hub = AvailabilityHub()
