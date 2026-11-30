from datetime import datetime, timezone

from fastapi.testclient import TestClient

from types import SimpleNamespace

from app.schemas.messaging import SendMessageRequest
from app.services import messaging as messaging_service
from shared.auth import CurrentUser
from shared.errors import AppError
import app.routes.messaging as messaging_route
from app.main import app
from shared.auth import create_access_token

import pytest
from starlette.websockets import WebSocketDisconnect

client = TestClient(app)


def test_open_thread_requires_authentication():
    response = client.post(
        "/api/v1/threads/open",
        json={"property_id": 2001},
    )

    assert response.status_code == 401


def test_guest_can_open_thread(monkeypatch):
    fake_thread = {
        "thread_id": "thread-test-123",
        "property_id": 2001,
        "guest_id": 1001,
        "host_id": 501,
        "reservation_id": None,
        "created_datetime": "2026-11-02T18:40:00Z",
        "last_message_at": None,
        "unread_count": 0,
    }

    monkeypatch.setattr(
        messaging_route,
        "open_or_reuse_thread",
        lambda payload, user, authorization: (fake_thread, True),
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/threads/open",
        json={"property_id": 2001},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201
    assert response.json()["data"]["thread_id"] == "thread-test-123"


def test_guest_reuses_existing_thread(monkeypatch):
    fake_thread = {
        "thread_id": "existing-thread-123",
        "property_id": 2001,
        "guest_id": 1001,
        "host_id": 501,
        "reservation_id": None,
        "created_datetime": "2026-11-02T18:40:00Z",
        "last_message_at": None,
        "unread_count": 0,
    }

    monkeypatch.setattr(
        messaging_route,
        "open_or_reuse_thread",
        lambda payload, user, authorization: (fake_thread, False),
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/threads/open",
        json={"property_id": 2001},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["thread_id"] == "existing-thread-123"


def test_host_can_open_thread(monkeypatch):
    fake_thread = {
        "thread_id": "host-thread-123",
        "property_id": 2001,
        "guest_id": 1001,
        "host_id": 501,
        "reservation_id": "9b2f6c1e-3d4a-4f5b-8c7d-1e2f3a4b5c6d",
        "created_datetime": "2026-11-02T18:40:00Z",
        "last_message_at": None,
        "unread_count": 0,
    }

    monkeypatch.setattr(
        messaging_route,
        "open_or_reuse_thread",
        lambda payload, user, authorization: (fake_thread, True),
    )

    token = create_access_token(501, "host")

    response = client.post(
        "/api/v1/threads/open",
        json={
            "property_id": 2001,
            "guest_id": 1001,
            "reservation_id": "9b2f6c1e-3d4a-4f5b-8c7d-1e2f3a4b5c6d",
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201
    assert response.json()["data"]["host_id"] == 501


def test_host_request_requires_guest_and_reservation():
    token = create_access_token(501, "host")

    response = client.post(
        "/api/v1/threads/open",
        json={"property_id": 2001},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 422

def test_participant_can_get_thread(monkeypatch):
    fake_thread = {
        "thread_id": "thread-test-123",
        "property": {
            "property_id": 2001,
            "title": "Sunny 2BR near Downtown San Jose",
        },
        "guest": {
            "guest_id": 1001,
            "name": "Maya C.",
        },
        "host": {
            "host_id": 501,
            "name": "Daniel Ortiz",
        },
        "reservation_id": None,
        "created_datetime": "2026-11-02T18:40:00Z",
        "last_message_at": None,
        "unread_count": 0,
    }

    monkeypatch.setattr(
        messaging_route,
        "get_thread_data",
        lambda payload, user: fake_thread,
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/threads/get",
        json={"thread_id": "thread-test-123"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["thread_id"] == "thread-test-123"
    assert response.json()["data"]["property"]["property_id"] == 2001

def test_guest_can_list_threads(monkeypatch):
    fake_threads = {
        "items": [
            {
                "thread_id": "thread-test-123",
                "property_title": "Sunny 2BR near Downtown San Jose",
                "other_party": {
                    "actor_id": "host:501",
                    "name": "Daniel Ortiz",
                },
                "last_message_preview": "Is parking included?",
                "last_message_at": None,
                "unread_count": 1,
            }
        ],
        "page": 1,
        "page_size": 20,
        "total": 1,
        "total_pages": 1,
    }

    monkeypatch.setattr(
        messaging_route,
        "list_threads_by_user",
        lambda payload, user: fake_threads,
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/threads/byUser",
        json={
            "unread_only": False,
            "page": 1,
            "page_size": 20,
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 1
    assert response.json()["data"]["items"][0]["thread_id"] == "thread-test-123"

def test_participant_can_list_messages(monkeypatch):
    fake_messages = {
        "items": [
            {
                "message_id": "message-test-123",
                "thread_id": "thread-test-123",
                "sender_id": "guest:1001",
                "receiver_id": "host:501",
                "timestamp": "2026-11-02T18:40:30Z",
                "message_text": "Is parking included?",
                "delivery_status": "read",
            }
        ],
        "next_before": None,
        "has_more": False,
    }

    monkeypatch.setattr(
        messaging_route,
        "list_messages",
        lambda payload, user: fake_messages,
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/messages/list",
        json={
            "thread_id": "thread-test-123",
            "limit": 50,
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["has_more"] is False
    assert response.json()["data"]["items"][0]["message_id"] == (
        "message-test-123"
    )

def test_participant_can_send_message(monkeypatch):
    fake_message = {
        "message_id": "message-test-123",
        "thread_id": "thread-test-123",
        "sender_id": "guest:1001",
        "receiver_id": "host:501",
        "timestamp": "2026-11-02T18:40:30Z",
        "message_text": "Is parking included?",
        "delivery_status": "sent",
    }

    monkeypatch.setattr(
        messaging_route,
        "send_message",
        lambda payload, user, idempotency_key, trace_id=None: (
            fake_message,
            True,
        ),
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/messages/send",
        json={
            "thread_id": "thread-test-123",
            "message_text": "Is parking included?",
        },
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": "test-idempotency-key-123",
        },
    )

    assert response.status_code == 201
    assert response.json()["data"]["message_id"] == "message-test-123"
    assert response.json()["data"]["delivery_status"] == "sent"

def test_participant_can_mark_messages_read(monkeypatch):
    fake_result = {
        "thread_id": "thread-test-123",
        "updated_count": 1,
        "unread_count": 0,
    }

    monkeypatch.setattr(
        messaging_route,
        "mark_messages_read",
        lambda payload, user: fake_result,
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/messages/markRead",
        json={
            "thread_id": "thread-test-123",
            "up_to_message_id": "message-test-123",
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["updated_count"] == 1
    assert response.json()["data"]["unread_count"] == 0

def test_websocket_rejects_invalid_token():
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect(
            "/api/v1/ws/messages?token=invalid-token"
        ):
            pass

    assert error.value.code == 4401

def test_guest_can_create_review(monkeypatch):
    fake_review = {
        "review_id": "review-test-123",
        "reservation_id": "9b2f6c1e-3d4a-4f5b-8c7d-1e2f3a4b5c6d",
        "property_id": 2001,
        "guest_id": 1001,
        "host_id": 501,
        "rating": 5,
        "review_text": "Clean, quiet, and very comfortable stay.",
        "created_datetime": "2026-12-21T10:00:00Z",
        "response_text": None,
    }

    monkeypatch.setattr(
        messaging_route,
        "create_review",
        lambda payload, user, trace_id=None: fake_review,
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/reviews/create",
        json={
            "reservation_id": "9b2f6c1e-3d4a-4f5b-8c7d-1e2f3a4b5c6d",
            "rating": 5,
            "review_text": "Clean, quiet, and very comfortable stay.",
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201
    assert response.json()["data"]["review_id"] == "review-test-123"
    assert response.json()["data"]["rating"] == 5

def test_booking_not_reservation_party_maps_to_thread_not_allowed(monkeypatch):
    class FakeResponse:
        status_code = 403

        def json(self):
            return {
                "error": {
                    "code": "NOT_RESERVATION_PARTY",
                    "message": "You are not part of this reservation.",
                    "fields": None,
                }
            }

    monkeypatch.setattr(
        messaging_service.httpx,
        "post",
        lambda *args, **kwargs: FakeResponse(),
    )

    with pytest.raises(AppError) as error:
        messaging_service._call_service(
            "http://localhost:8121/api/v1/bookings/get",
            {"reservation_id": "reservation-123"},
            "Bearer test-token",
        )

    assert error.value.status_code == 403
    assert error.value.code == "THREAD_NOT_ALLOWED"

def test_send_message_increments_unread_count(monkeypatch):
    class FakeCollection:
        def __init__(self, name):
            self.name = name
            self.update_calls = []

        def find_one(self, *args, **kwargs):
            if self.name == "threads":
                return {
                    "thread_id": "thread-test-123",
                    "property_id": 2001,
                    "guest_id": 1001,
                    "host_id": 501,
                }
            return None

        def count_documents(self, *args, **kwargs):
            return 0

        def insert_one(self, *args, **kwargs):
            return None

        def update_one(self, query, update):
            self.update_calls.append((query, update))

    threads = FakeCollection("threads")
    messages = FakeCollection("messages")

    class FakeDatabase:
        def __getitem__(self, name):
            return {
                "threads": threads,
                "messages": messages,
            }[name]

    monkeypatch.setattr(
        messaging_service,
        "get_mongo_db",
        lambda: FakeDatabase(),
    )

    monkeypatch.setattr(
        messaging_service,
        "_publish_message_sent",
        lambda *args, **kwargs: None,
    )

    user = CurrentUser(
        user_id="1001",
        role="guest",
        actor_id="guest:1001",
        jti="test-jti",
        exp=9999999999,
    )

    payload = SendMessageRequest(
        thread_id="thread-test-123",
        message_text="Is parking included?",
    )

    message, created = messaging_service.send_message(
        payload=payload,
        user=user,
        idempotency_key="test-idempotency-key",
    )

    assert created is True
    assert message["receiver_id"] == "host:501"
    assert threads.update_calls == [
        (
            {"thread_id": "thread-test-123"},
            {"$inc": {"unread_count": 1}},
        )
    ]

def test_websocket_receives_new_message(monkeypatch):
    fake_message = {
        "message_id": "message-ws-123",
        "thread_id": "thread-ws-123",
        "sender_id": "guest:1001",
        "receiver_id": "host:501",
        "timestamp": "2026-11-02T18:40:30Z",
        "message_text": "Hello from the guest",
        "delivery_status": "sent",
    }

    monkeypatch.setattr(
        messaging_route,
        "send_message",
        lambda payload, user, idempotency_key, trace_id=None: (
            fake_message,
            True,
        ),
    )

    host_token = create_access_token(501, "host")
    guest_token = create_access_token(1001, "guest")

    with client.websocket_connect(
        f"/api/v1/ws/messages?token={host_token}"
    ) as websocket:
        response = client.post(
            "/api/v1/messages/send",
            json={
                "thread_id": "thread-ws-123",
                "message_text": "Hello from the guest",
            },
            headers={
                "Authorization": f"Bearer {guest_token}",
                "Idempotency-Key": "ws-test-message-123",
            },
        )

        assert response.status_code == 201

        received = websocket.receive_json()

    assert received["message_id"] == "message-ws-123"
    assert received["receiver_id"] == "host:501"
    assert received["message_text"] == "Hello from the guest"

def test_signed_in_user_can_get_review(monkeypatch):
    fake_review = {
        "review_id": "507f1f77bcf86cd799439011",
        "property_id": 1,
        "guest_name": "Test Guest",
        "rating": 5,
        "review_text": "Excellent stay and very clean property.",
        "created_datetime": "2026-11-30T10:00:00Z",
        "response_text": None,
        "responded_datetime": None,
    }

    monkeypatch.setattr(
        messaging_route,
        "get_review",
        lambda payload, user, authorization: fake_review,
    )

    token = create_access_token(1001, "guest")

    response = client.post(
        "/api/v1/reviews/get",
        json={"review_id": "507f1f77bcf86cd799439011"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["review_id"] == (
        "507f1f77bcf86cd799439011"
    )
    assert response.json()["data"]["guest_name"] == "Test Guest"

def test_booking_events_manage_review_eligibility(monkeypatch):
    class FakeEligibility:
        def __init__(self):
            self.update_calls = []
            self.delete_calls = []

        def update_one(self, query, update, upsert=False):
            self.update_calls.append((query, update, upsert))

        def delete_one(self, query):
            self.delete_calls.append(query)

    eligibility = FakeEligibility()

    class FakeDatabase:
        def __getitem__(self, name):
            assert name == "review_eligibility"
            return eligibility

    monkeypatch.setattr(
        messaging_service,
        "get_mongo_db",
        lambda: FakeDatabase(),
    )

    approved_event = SimpleNamespace(
        event_type="booking.approved",
        payload={
            "reservation_id": "reservation-123",
            "property_id": 1,
            "guest_id": 1001,
            "host_id": 501,
            "check_in": "2026-12-01",
            "check_out": "2026-12-05",
        },
    )

    messaging_service.handle_booking_event(approved_event)

    assert eligibility.update_calls[0][0] == {
        "reservation_id": "reservation-123"
    }
    assert eligibility.update_calls[0][2] is True
    assert (
        eligibility.update_calls[0][1]["$set"]["check_out"]
        == "2026-12-05"
    )

    cancelled_event = SimpleNamespace(
        event_type="booking.cancelled",
        payload={
            "reservation_id": "reservation-123",
        },
    )

    messaging_service.handle_booking_event(cancelled_event)

    assert eligibility.delete_calls == [
        {"reservation_id": "reservation-123"}
    ]


def test_review_created_event_contains_required_fields(monkeypatch):
    published = {}

    class FakeProducer:
        def __init__(self, *args, **kwargs):
            pass

        def publish(self, topic, event, key=None):
            published["topic"] = topic
            published["event"] = event
            published["key"] = key

        def close(self):
            pass

    monkeypatch.setattr(
        messaging_service,
        "EnvelopeProducer",
        FakeProducer,
    )

    review = {
        "review_id": "507f1f77bcf86cd799439011",
        "reservation_id": "reservation-123",
        "property_id": 2001,
        "guest_id": 1001,
        "host_id": 501,
        "rating": 5,
        "review_text": "Clean, quiet, and very comfortable stay.",
        "created_datetime": datetime(
            2026,
            11,
            30,
            10,
            0,
            tzinfo=timezone.utc,
        ),
    }

    user = CurrentUser(
        user_id="1001",
        role="guest",
        actor_id="guest:1001",
        jti="test-jti",
        exp=9999999999,
    )

    messaging_service._publish_review_created(
        review,
        user,
        trace_id="review-trace-123",
    )

    event = published["event"]
    assert published["topic"] == "review.created"
    assert published["key"] == "2001"
    assert event.trace_id == "review-trace-123"
    assert event.payload == {
        "review_id": "507f1f77bcf86cd799439011",
        "reservation_id": "reservation-123",
        "property_id": 2001,
        "guest_id": 1001,
        "host_id": 501,
        "rating": 5,
        "review_text": "Clean, quiet, and very comfortable stay.",
        "created_datetime": "2026-11-30T10:00:00+00:00",
    }