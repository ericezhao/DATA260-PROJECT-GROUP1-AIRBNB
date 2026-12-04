"""WS /ws/properties/{property_id}/availability?token=<jwt>  (API doc 7.4).

Server -> client: {"type": "availability_changed", "property_id", "availability_version",
"unavailable_ranges": [{"start_date", "end_date", "status": "unavailable"}], "trace_id", "event_timestamp"}.
Close codes: 4401 invalid/missing token, 4404 unknown property (or not visible to the caller).
"""
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.database.session import session_factory
from app.realtime.hub import hub
from app.repositories import properties as repo
from app.services.properties import HIDDEN_STATUSES, is_owner
from shared.auth import WS_CLOSE_UNAUTHORIZED, ws_user_from_token
from shared.errors import AppError

router = APIRouter()
WS_CLOSE_NOT_FOUND = 4404


@router.websocket("/ws/properties/{property_id}/availability")
async def availability_socket(websocket: WebSocket, property_id: int, token: Optional[str] = None):
    await websocket.accept()
    try:
        user = ws_user_from_token(token)
    except AppError:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Invalid token")
        return
    with session_factory()() as db:
        found = repo.get_status_and_host(db, property_id)
    if found is None or found[0] == "deleted" or (found[0] in HIDDEN_STATUSES and not is_owner(user, found[1])):
        await websocket.close(code=WS_CLOSE_NOT_FOUND, reason="Property not found")
        return
    hub.add(property_id, websocket)
    try:
        while True:
            await websocket.receive_text()          # client messages are ignored; keeps the socket open
    except WebSocketDisconnect:
        pass
    finally:
        hub.remove(property_id, websocket)
