"""Authenticated live Booking status notifications."""

import asyncio
import logging
import time

from anyio import CancelScope
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.database.connection import get_session_factory
from app.services.deletion import deleted_property_owner
from app.services.property_client import get_property_client
from shared.auth import WS_CLOSE_UNAUTHORIZED, jwt_auth, ws_user_from_token
from shared.errors import AppError

router = APIRouter()


def _former_owner(property_id: int) -> int | None:
    with get_session_factory()() as session:
        return deleted_property_owner(session, property_id)


class BookingSocketLogFilter(logging.Filter):
    """The WebSocket handshake uses a JWT query parameter."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                "/ws/bookings" if isinstance(value, str) and value.startswith("/ws/bookings?") else value
                for value in record.args
            )
        return True


@router.websocket("/ws/bookings")
async def booking_socket(socket: WebSocket) -> None:
    token = socket.query_params.get("token")
    origin = socket.headers.get("origin")
    await socket.accept()
    try:
        if origin and origin not in settings.cors_origin_list and "*" not in settings.cors_origin_list:
            raise ValueError("Origin is not allowed")
        user = await run_in_threadpool(ws_user_from_token, token)
        identifier = int(user.user_id)
        if user.role not in {"guest", "host"} or identifier <= 0 or str(identifier) != user.user_id:
            raise ValueError("Invalid Booking identity")
    except (AppError, ValueError):
        await socket.close(code=WS_CLOSE_UNAUTHORIZED)
        return

    hub = socket.app.state.booking_notifications
    queue = hub.subscribe(user.role, identifier)
    receiver = asyncio.create_task(socket.receive())
    delivery = asyncio.create_task(queue.get())
    properties = get_property_client() if user.role == "host" else None
    try:
        while True:
            remaining = user.exp - time.time()
            if remaining <= 0:
                await socket.close(code=WS_CLOSE_UNAUTHORIZED)
                return
            done, _ = await asyncio.wait(
                {receiver, delivery}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                await socket.close(code=WS_CLOSE_UNAUTHORIZED)
                return
            if receiver in done:
                if receiver.result()["type"] == "websocket.disconnect":
                    return
                receiver = asyncio.create_task(socket.receive())
            if delivery in done:
                event = delivery.result()
                delivery = asyncio.create_task(queue.get())
                if event is None:
                    await socket.close(code=1013)
                    return
                if await run_in_threadpool(jwt_auth.is_revoked, user.jti):
                    await socket.close(code=WS_CLOSE_UNAUTHORIZED)
                    return
                if properties is not None:
                    try:
                        prop = await run_in_threadpool(
                            properties.get, event.property_id, bearer=f"Bearer {token}",
                            trace_id=event.message["trace_id"],
                        )
                    except AppError:
                        continue
                    if prop is None:
                        # A soft-deleted listing is absent from Property's read API.
                        if (event.message["status"] != "cancelled" or event.host_id != identifier
                                or await run_in_threadpool(_former_owner, event.property_id) != identifier):
                            continue
                    elif prop.host_id != identifier:
                        continue
                if user.exp <= time.time():
                    await socket.close(code=WS_CLOSE_UNAUTHORIZED)
                    return
                await socket.send_json(event.message)
    except WebSocketDisconnect:
        return
    finally:
        hub.unsubscribe(queue)
        for task in (receiver, delivery):
            task.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(receiver, delivery, return_exceptions=True)
