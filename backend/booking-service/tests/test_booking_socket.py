"""WebSocket authorization, event projection, and opt-in Kafka round-trip."""

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.kafka.notifications import NotificationHub, notification
from app.main import app
from app.routes import booking_socket
from app.services.booking_events import BookingKafkaProducer
from shared.auth import create_access_token
from shared.auth import jwt_auth
from shared.kafka.envelope import encode_event, new_event


@pytest.fixture
def fake_auth(monkeypatch):
    monkeypatch.setattr(jwt_auth, "_secret", lambda: "booking-socket-test-secret-32-bytes-long")
    monkeypatch.setattr(jwt_auth, "is_revoked", lambda _jti: False)


@pytest.fixture
def socket_app(fake_auth, monkeypatch):
    monkeypatch.setattr(NotificationHub, "consume", lambda hub, loop: hub.stop.wait())
    monkeypatch.setattr(booking_socket, "get_property_client", lambda: SimpleNamespace(
        get=lambda property_id, **_kw: SimpleNamespace(host_id={7: 51, 8: 52}.get(property_id)),
    ))
    with TestClient(app) as client:
        yield client


def url(user_id, role="guest"):
    return f"/ws/bookings?token={create_access_token(user_id, role)}"


def event(topic="booking.pending", *, guest=101, host=51, property_id=7, **extra):
    identifier = str(uuid4())
    return new_event(
        topic, source_service="booking-worker", actor_id="service:booking-worker", entity_type="reservation",
        entity_id=identifier, trace_id=str(uuid4()), payload={
            "reservation_id": identifier, "property_id": property_id, "guest_id": guest, "host_id": host, **extra,
        },
    )


def send(client, envelope):
    hub = app.state.booking_notifications
    client.portal.call(hub.deliver, notification(envelope.event_type, encode_event(envelope)))


def wait_for_clients(client, count):
    async def wait():
        for _ in range(200):
            if len(app.state.booking_notifications.clients) == count:
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"Expected {count} authenticated sockets")
    client.portal.call(wait)


@pytest.mark.parametrize("path", ["/ws/bookings", "/ws/bookings?token=nope"])
def test_invalid_token_closes_4401(socket_app, path):
    with socket_app.websocket_connect(path) as connection:
        with pytest.raises(WebSocketDisconnect) as closed:
            connection.receive_json()
        assert closed.value.code == 4401


def test_expired_token_closes_4401(socket_app):
    token = create_access_token(101, "guest", expires_minutes=-1)
    with socket_app.websocket_connect(f"/ws/bookings?token={token}") as connection:
        with pytest.raises(WebSocketDisconnect) as closed:
            connection.receive_json()
        assert closed.value.code == 4401


def test_token_is_omitted_from_handshake_log():
    record = logging.LogRecord(
        "uvicorn.error", logging.INFO, "", 1, "WebSocket %s accepted", ("/ws/bookings?token=private",), None,
    )
    assert booking_socket.BookingSocketLogFilter().filter(record)
    assert record.getMessage() == "WebSocket /ws/bookings accepted"


def test_origin_and_role_checks(socket_app):
    for address, headers in [
        (url("internal", "service"), {}), (url(101), {"Origin": "https://untrusted.example"}),
    ]:
        with socket_app.websocket_connect(address, headers=headers) as connection:
            with pytest.raises(WebSocketDisconnect) as closed:
                connection.receive_json()
            assert closed.value.code == 4401


def test_simultaneous_guest_and_host_isolation(socket_app):
    with (
        socket_app.websocket_connect(url(101)) as guest,
        socket_app.websocket_connect(url(102)) as other_guest,
        socket_app.websocket_connect(url(51, "host")) as host,
        socket_app.websocket_connect(url(52, "host")) as other_host,
    ):
        wait_for_clients(socket_app, 4)
        first = event()
        mismatched_ownership = event(guest=999, host=51, property_id=8)
        second = event(guest=102, host=52, property_id=8)
        send(socket_app, mismatched_ownership)
        send(socket_app, first)
        send(socket_app, second)
        for connection, expected in [(guest, first), (host, first), (other_guest, second), (other_host, second)]:
            message = connection.receive_json()
            assert message == {
                "type": "reservation_status", "reservation_id": expected.entity.entity_id,
                "status": "pending_host", "previous_status": "processing", "reason": None,
                "trace_id": expected.trace_id,
                "event_timestamp": expected.timestamp.isoformat().replace("+00:00", "Z"),
            }
    wait_for_clients(socket_app, 0)


def test_disconnect_reconnect_does_not_replay(socket_app):
    with socket_app.websocket_connect(url(101)):
        wait_for_clients(socket_app, 1)
    wait_for_clients(socket_app, 0)
    send(socket_app, event())
    with socket_app.websocket_connect(url(101)) as returned:
        wait_for_clients(socket_app, 1)
        fresh = event("booking.rejected", reason="DATES_UNAVAILABLE")
        send(socket_app, fresh)
        message = returned.receive_json()
        assert message["reservation_id"] == fresh.entity.entity_id
        assert message["status"] == "rejected" and message["reason"] == "DATES_UNAVAILABLE"


@pytest.mark.parametrize(("topic", "expected", "details"), [
    ("booking.requested", "processing", {}),
    ("booking.approved", "approved", {}),
    ("booking.declined", "declined", {"reason": "Maintenance"}),
    ("booking.cancelled", "cancelled", {"previous_status": "approved"}),
    ("booking.cancelled", "expired", {"previous_status": "pending_host", "cancellation_reason": "hold_expired"}),
])
def test_lifecycle_projection(topic, expected, details):
    envelope = event(topic, **details)
    mapped = notification(topic, encode_event(envelope))
    assert mapped.message["status"] == expected
    assert datetime.fromisoformat(mapped.message["event_timestamp"]) == envelope.timestamp.astimezone(timezone.utc)


def test_actor_cannot_label_normal_cancellation_as_expiration():
    envelope = event("booking.cancelled", previous_status="pending_host", cancellation_reason="hold_expired")
    envelope.actor_id = "guest:101"
    assert notification(envelope.event_type, encode_event(envelope)).message["status"] == "cancelled"


@pytest.mark.skipif(os.getenv("RUN_BOOKING_KAFKA") != "1", reason="requires isolated Kafka")
def test_real_kafka_notification(fake_auth):
    producer = BookingKafkaProducer("booking-socket-test")
    try:
        with TestClient(app) as client, client.websocket_connect(url(101)) as listener:
            wait_for_clients(client, 1)
            deadline = time.monotonic() + 10
            async def received(connection, seconds):
                # Wait for the API's receive stream without blocking the test portal.
                return await asyncio.wait_for(connection._send_rx.receive(), timeout=seconds)

            while time.monotonic() < deadline:
                envelope = event()
                producer.publish_booking(envelope, 7)
                try:
                    frame = listener.portal.call(received, listener, 0.8)
                except TimeoutError:
                    continue
                actual = json.loads(frame["text"])
                assert actual["reservation_id"] == envelope.entity.entity_id
                assert actual["trace_id"] == envelope.trace_id
                break
            else:
                pytest.fail("WebSocket did not receive a live Kafka status event")
    finally:
        producer.close()


def test_revoked_connection_rechecks_denylist_before_sending(socket_app, monkeypatch):
    with socket_app.websocket_connect(url(101)) as connection:
        wait_for_clients(socket_app, 1)
        monkeypatch.setattr(jwt_auth, "is_revoked", lambda _jti: True)
        send(socket_app, event())
        with pytest.raises(WebSocketDisconnect) as closed:
            connection.receive_json()
        assert closed.value.code == 4401


def test_deleted_property_cancellation_reaches_only_parties_and_deduplicates(socket_app, monkeypatch):
    monkeypatch.setattr(booking_socket, "get_property_client", lambda: SimpleNamespace(get=lambda *_a, **_k: None))
    monkeypatch.setattr(booking_socket, "_former_owner", lambda property_id: 51 if property_id == 7 else None)
    cancellation = event(
        "booking.cancelled", previous_status="processing", cancellation_reason="property_deleted",
    )
    next_cancellation = event(
        "booking.cancelled", previous_status="pending_host", cancellation_reason="property_deleted",
    )
    with (
        socket_app.websocket_connect(url(101)) as guest,
        socket_app.websocket_connect(url(51, "host")) as host,
        socket_app.websocket_connect(url(52, "host")) as other_host,
    ):
        wait_for_clients(socket_app, 3)
        wrong_listing = event(
            "booking.cancelled", property_id=8, host=51,
            previous_status="pending_host", cancellation_reason="property_deleted",
        )
        send(socket_app, wrong_listing)
        send(socket_app, cancellation)
        send(socket_app, cancellation)
        send(socket_app, next_cancellation)
        assert guest.receive_json()["reservation_id"] == wrong_listing.entity.entity_id
        for socket in (guest, host):
            first, second = socket.receive_json(), socket.receive_json()
            assert first["reservation_id"] == cancellation.entity.entity_id
            assert first["reason"] == "property_deleted"
            assert second["reservation_id"] == next_cancellation.entity.entity_id
        # Authenticate the unrelated host's socket delivery via a distinct sentinel.
        monkeypatch.setattr(booking_socket, "_former_owner", lambda property_id: 52 if property_id == 8 else None)
        sentinel = event(
            "booking.cancelled", guest=102, property_id=8, host=52,
            previous_status="pending_host", cancellation_reason="property_deleted",
        )
        send(socket_app, sentinel)
        assert other_host.receive_json()["reservation_id"] == sentinel.entity.entity_id
