from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.database import repository as repo
from app.database.connection import get_session_factory
from app.main import app
from app.models.deletion import DeletionFence
from app.models.request_intent import BookingRequestIntent
from app.models.reservations import IdempotencyKey, PropertyLock, Reservation, ReservationNight, StatusHistory
from app.schemas.reservations import BookingRequest
from app.services.booking_events import get_booking_publisher
from app.services.property_client import HttpPropertyClient, PropertyRecord, get_property_client
from app.services.status import ReservationStatus as Status
from shared.auth import create_access_token
from shared.auth import jwt_auth
from shared.errors import AppError

PREFIX = "/api/v1/bookings/"
TODAY = datetime.now(timezone.utc).date()


class FakeProperty:
    def __init__(self, property_id, host_id):
        self.property_id = property_id
        self.host_id = host_id
        self.status = "active"
        self.price = "175.00"
        self.missing = False
        self.unavailable = False

    def payload(self):
        return {
            "property_id": self.property_id, "host": {"host_id": self.host_id},
            "title": "Downtown San Jose", "capacity": 4, "status": self.status,
            "nightly_price": self.price, "cleaning_fee": "60.00", "currency": "USD",
        }

    def get(self, property_id, **kwargs):
        if self.unavailable:
            raise AppError(503, "PROPERTY_SERVICE_UNAVAILABLE", "Property details are unavailable.")
        if self.missing or property_id != self.property_id:
            return None
        return PropertyRecord.model_validate(self.payload())


class RecordingPublisher:
    def __init__(self):
        self.events = []
        self.fail = False

    def accept(self, session, event, *, property_id):
        if self.fail:
            raise AppError(503, "BROKER_UNAVAILABLE", "Cannot stage event.")
        self.events.append((event, property_id))


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(jwt_auth, "is_revoked", lambda _jti: False)
    monkeypatch.setattr(jwt_auth, "_secret", lambda: "test-booking-key-for-hs256-at-least-32-bytes")
    with TestClient(app) as client:
        yield client


def token(identifier, role, expires=None):
    return {"Authorization": f"Bearer {create_access_token(identifier, role, expires)}"}


def response_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert response.headers["X-Trace-ID"] == response.json()["meta"]["trace_id"]


def booking_body(property_id=2001, start=2, end=4):
    return {
        "property_id": property_id, "check_in": (TODAY + timedelta(days=start)).isoformat(),
        "check_out": (TODAY + timedelta(days=end)).isoformat(), "guest_count": 2,
    }


def test_openapi(api):
    paths = api.get("/openapi.json").json()["paths"]
    expected = {"request", "get", "byProperty", "byGuest", "approve", "decline", "cancel"}
    assert {path.removeprefix(PREFIX) for path in paths if path.startswith(PREFIX)} == expected
    for name in expected:
        operation = paths[PREFIX + name]["post"]
        assert operation["security"] == [{"HTTPBearer": []}]
        assert "requestBody" in operation and "401" in operation["responses"]
        if name in {"request", "approve", "decline", "cancel"}:
            parameter, = operation["parameters"]
            assert (parameter["name"], parameter["required"], parameter["schema"]["format"]) == (
                "Idempotency-Key", True, "uuid",
            )


@pytest.mark.parametrize(("headers", "code"), [
    ({}, "UNAUTHORIZED"), ({"Authorization": "Bearer invalid"}, "UNAUTHORIZED"),
])
def test_missing_or_invalid_jwt(api, headers, code):
    response_error(api.post(PREFIX + "byGuest", json={}, headers=headers), 401, code)


def test_expired_token_and_wrong_role(api):
    response_error(api.post(PREFIX + "byGuest", json={}, headers=token(1, "guest", -1)), 401, "TOKEN_EXPIRED")
    response_error(api.post(PREFIX + "byGuest", json={}, headers=token(2, "host")), 403, "ROLE_FORBIDDEN")
    response_error(api.post(PREFIX + "byProperty", json={"property_id": 1}, headers=token(1, "guest")),
                   403, "ROLE_FORBIDDEN")


@pytest.mark.parametrize(("operation", "body", "role", "code"), [
    ("request", {**booking_body(), "guest_id": 12}, "guest", "VALIDATION_ERROR"),
    ("request", {**booking_body(), "guest_count": 0}, "guest", "VALIDATION_ERROR"),
    ("request", {**booking_body(), "check_in": "invalid"}, "guest", "INVALID_DATE_RANGE"),
    ("request", {**booking_body(), "guest_message": "x" * 1001}, "guest", "VALIDATION_ERROR"),
    ("get", {"reservation_id": "bad"}, "guest", "VALIDATION_ERROR"),
    ("decline", {"reservation_id": str(uuid4()), "reason": "a" * 501}, "host", "VALIDATION_ERROR"),
    ("cancel", {"reservation_id": str(uuid4()), "cancellation_reason": "a" * 501}, "host", "VALIDATION_ERROR"),
    ("byGuest", {"scope": "invalid"}, "guest", "INVALID_FILTER"),
    ("byProperty", {"property_id": 1, "status": ["unknown"]}, "host", "INVALID_FILTER"),
    ("byProperty", {"property_id": 1, "date_from": "2030-02-01", "date_to": "2030-01-01"},
     "host", "INVALID_FILTER"),
    ("byGuest", {"page_size": 101}, "guest", "INVALID_FILTER"),
])
def test_validation(api, operation, body, role, code):
    headers = {**token(1, role), "Idempotency-Key": str(uuid4())}
    response_error(api.post(PREFIX + operation, json=body, headers=headers), 422, code)


@pytest.mark.parametrize("key", [None, "invalid"])
def test_idempotency_header_validation(api, key):
    headers = token(1, "guest")
    if key:
        headers["Idempotency-Key"] = key
    response = api.post(PREFIX + "request", json=booking_body(), headers=headers)
    response_error(response, 422, "VALIDATION_ERROR")
    assert "Idempotency-Key" in response.json()["error"]["fields"]


@pytest.mark.parametrize("status", [200, 404, 500, 501])
def test_property_adapter_wire_contract(monkeypatch, status):
    fake = FakeProperty(2001, 501)

    def post(url, *, json, headers, timeout):
        assert url == "http://property:8111/api/v1/properties/get"
        assert json == {"property_id": 2001, "check_in": TODAY.isoformat(),
                        "check_out": (TODAY + timedelta(days=1)).isoformat()}
        assert headers == {"Authorization": "Bearer test", "X-Trace-ID": "trace"}
        payload = {"data": fake.payload()}
        if status == 404:
            payload = {"error": {"code": "PROPERTY_NOT_FOUND"}}
        elif status == 501:
            return httpx.Response(404, json={"detail": "Not Found"}, request=httpx.Request("POST", url))
        return httpx.Response(status, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    client = HttpPropertyClient("http://property:8111/")

    def get():
        return client.get(
            2001, bearer="Bearer test", trace_id="trace", check_in=TODAY, check_out=TODAY + timedelta(days=1),
        )

    if status == 200:
        assert get().host_id == 501
    elif status == 404:
        assert get() is None
    else:
        with pytest.raises(AppError, match="unavailable"):
            get()


mysql = pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="requires migrated MySQL")


class ApiScenario:
    def __init__(self, client):
        self.client = client
        self.guest_id = uuid4().int % (2**60) + 10
        self.host_id = self.guest_id + 1
        self.property_id = self.guest_id + 2
        self.property = FakeProperty(self.property_id, self.host_id)
        self.publisher = RecordingPublisher()
        self.keys = []

    def post(self, route, json, *, role="guest", other=False, key=None):
        identifier = self.guest_id if role == "guest" else self.host_id
        headers = token(identifier + 3 * other, role)
        if route in {"request", "approve", "decline", "cancel"}:
            key = key or str(uuid4())
            self.keys.append(key)
            headers["Idempotency-Key"] = key
        return self.client.post(PREFIX + route, json=json, headers=headers)

    def seed(self, *, start=2, end=4, target=Status.PENDING_HOST, guest=None, host=None):
        reservation_id, trace_id = uuid4(), uuid4()
        request = BookingRequest.model_validate(booking_body(self.property_id, max(start, 0), max(end, 1)))
        with get_session_factory().begin() as session:
            row = repo.create_processing_request(
                session, reservation_id, request, guest_id=guest or self.guest_id,
                actor_id=f"guest:{guest or self.guest_id}", trace_id=trace_id,
            )
            row.check_in = TODAY + timedelta(days=start)
            row.check_out = TODAY + timedelta(days=end)
            repo.create_reservation_from_worker(
                session, reservation_id, host_id=host or self.host_id, nightly_price=Decimal("175"),
                cleaning_fee=Decimal("60"), actor_id="service:booking-worker", trace_id=trace_id,
            )
            if target != Status.PENDING_HOST:
                repo.change_reservation_status(
                    session, reservation_id, target, actor_id=f"host:{self.host_id}", trace_id=trace_id,
                )
        return {"reservation_id": str(reservation_id)}

    def state(self, body):
        with get_session_factory()() as session:
            identifier = body["reservation_id"]
            row = session.get(Reservation, identifier)
            holds = session.scalar(select(func.count()).select_from(ReservationNight).where(
                ReservationNight.reservation_id == identifier,
            ))
            history = session.scalar(select(func.count()).select_from(StatusHistory).where(
                StatusHistory.reservation_id == identifier,
            ))
            return row.status if row else None, holds, history


@pytest.fixture
def scenario(api, monkeypatch):
    test = ApiScenario(api)
    monkeypatch.setitem(app.dependency_overrides, get_property_client, lambda: test.property)
    monkeypatch.setitem(app.dependency_overrides, get_booking_publisher, lambda: test.publisher)
    yield test
    with get_session_factory().begin() as session:
        ids = select(Reservation.reservation_id).where(Reservation.property_id == test.property_id)
        session.execute(delete(ReservationNight).where(ReservationNight.reservation_id.in_(ids)))
        session.execute(delete(StatusHistory).where(StatusHistory.reservation_id.in_(ids)))
        session.execute(delete(Reservation).where(Reservation.property_id == test.property_id))
        session.execute(delete(PropertyLock).where(PropertyLock.property_id == test.property_id))
        session.execute(delete(IdempotencyKey).where(IdempotencyKey.idempotency_key.in_(test.keys)))
        session.execute(delete(BookingRequestIntent).where(BookingRequestIntent.property_id == test.property_id))
        session.execute(delete(DeletionFence).where(DeletionFence.entity_id.in_((test.guest_id, test.property_id))))


@mysql
def test_request_processing_and_replay(scenario):
    key = str(uuid4())
    body = booking_body(scenario.property_id)
    response = scenario.post("request", body, key=key)
    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "processing"
    assert data["trace_id"] == response.headers["X-Trace-ID"]
    lookup = {"reservation_id": data["reservation_id"]}
    assert scenario.state(lookup) == (None, 0, 0)
    assert scenario.post("request", {**body, "guest_message": None}, key=key).json() == response.json()
    response_error(scenario.post("request", {**body, "guest_count": 3}, key=key), 409, "IDEMPOTENCY_KEY_REUSED")
    response_error(scenario.post("request", body, key=key, other=True), 409, "IDEMPOTENCY_KEY_REUSED")
    assert len(scenario.publisher.events) == 1
    event, partition = scenario.publisher.events[0]
    assert event.event_type == "booking.requested"
    assert event.payload["guest_id"] == scenario.guest_id and partition == scenario.property_id
    for role in ("guest", "host"):
        details = scenario.post("get", lookup, role=role)
        assert details.status_code == 200, details.text
        details = details.json()["data"]
        assert details["price_breakdown"] is None and details["status"] == "processing"
        assert details["status_history"][0]["status"] == "processing"
    listing = scenario.post("byGuest", {"scope": "all"}).json()["data"]
    assert listing["total"] == 1 and listing["items"][0]["status"] == "processing"
    response_error(scenario.post("get", lookup, other=True), 403, "NOT_RESERVATION_PARTY")
    response_error(scenario.post("cancel", lookup), 409, "INVALID_STATUS_TRANSITION")
    response_error(scenario.post("cancel", lookup, other=True), 403, "NOT_RESERVATION_PARTY")
    with get_session_factory().begin() as session:
        reservation_id, trace_id = event.entity.entity_id, event.trace_id
        repo.create_processing_request(
            session, UUID(reservation_id), BookingRequest.model_validate(body), guest_id=scenario.guest_id,
            actor_id=event.actor_id, trace_id=UUID(trace_id),
        )
        repo.create_reservation_from_worker(
            session, UUID(reservation_id), host_id=scenario.host_id, nightly_price=Decimal("175"),
            cleaning_fee=Decimal("60"), actor_id="service:booking-worker", trace_id=UUID(trace_id),
        )
    assert scenario.post("get", lookup).json()["data"]["status"] == "pending_host"
    assert scenario.post("byGuest", {}).json()["data"]["total"] == 1


@mysql
@pytest.mark.parametrize(("start", "end"), [(-1, 1), (2, 2), (2, 33)])
def test_request_date_range(scenario, start, end):
    response_error(scenario.post("request", booking_body(scenario.property_id, start, end)),
                   422, "INVALID_DATE_RANGE")


@mysql
@pytest.mark.parametrize(("mode", "status", "code"), [
    ("missing", 404, "PROPERTY_NOT_FOUND"), ("inactive", 404, "PROPERTY_NOT_FOUND"),
    ("capacity", 422, "CAPACITY_EXCEEDED"), ("unavailable", 503, "PROPERTY_SERVICE_UNAVAILABLE"),
])
def test_request_property_validation(scenario, mode, status, code):
    scenario.property.missing = mode == "missing"
    scenario.property.unavailable = mode == "unavailable"
    if mode == "inactive":
        scenario.property.status = "inactive"
    body = booking_body(scenario.property_id)
    if mode == "capacity":
        body["guest_count"] = 5
    response_error(scenario.post("request", body), status, code)
    assert scenario.publisher.events == []


@mysql
def test_missing_existing_and_price_snapshot(scenario):
    response_error(scenario.post("get", {"reservation_id": str(uuid4())}), 404, "RESERVATION_NOT_FOUND")
    lookup = scenario.seed()
    scenario.property.price = "999.00"
    response_error(scenario.post("get", lookup, role="host", other=True), 403, "NOT_RESERVATION_PARTY")
    response_error(scenario.post("get", lookup, other=True), 403, "NOT_RESERVATION_PARTY")
    response = scenario.post("get", lookup)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["price_breakdown"]["service_fee"] == "35.00"
    assert data["price_breakdown"]["total"] == "445.00"
    assert [entry["status"] for entry in data["status_history"]] == ["processing", "pending_host"]


@mysql
def test_guest_scope_boundaries_and_pagination(scenario):
    upcoming = scenario.seed(start=0, end=1)
    past = scenario.seed(start=-5, end=-3, target=Status.APPROVED)
    scenario.seed(start=-3, end=0, target=Status.APPROVED)
    cancelled = scenario.seed(start=2, end=3, target=Status.CANCELLED)
    scenario.seed(start=8, end=9, guest=scenario.guest_id + 3)
    for scope, expected in (("upcoming", upcoming), ("past", past), ("cancelled", cancelled)):
        response = scenario.post("byGuest", {"scope": scope})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["total"] == 1 and data["items"][0]["reservation_id"] == expected["reservation_id"]
    page = scenario.post("byGuest", {"scope": "all", "page_size": 2, "page": 2}).json()["data"]
    assert page["total"] == 4 and page["total_pages"] == 2 and len(page["items"]) == 2


@mysql
def test_host_filter_and_ownership(scenario):
    later = scenario.seed(start=8, end=9, target=Status.APPROVED)
    earlier = scenario.seed(start=2, end=4)
    scenario.seed(start=4, end=5, target=Status.DECLINED)
    scenario.seed(start=6, end=7, host=scenario.host_id + 3)
    filters = {"property_id": scenario.property_id, "status": ["pending_host", "approved"],
               "date_from": booking_body(start=2)["check_in"], "date_to": booking_body(start=8)["check_in"]}
    result = scenario.post("byProperty", filters, role="host")
    assert result.status_code == 200, result.text
    assert [item["reservation_id"] for item in result.json()["data"]["items"]] == [
        earlier["reservation_id"], later["reservation_id"],
    ]
    response_error(scenario.post("byProperty", filters, role="host", other=True), 403, "NOT_PROPERTY_HOST")
    scenario.property.missing = True
    response_error(scenario.post("byProperty", filters, role="host"), 404, "PROPERTY_NOT_FOUND")


@mysql
def test_approve_replay_invalid_transition_and_holds(scenario):
    lookup = scenario.seed()
    response_error(scenario.post("approve", lookup, role="host", other=True), 403, "NOT_PROPERTY_HOST")
    key = str(uuid4())
    response = scenario.post("approve", lookup, role="host", key=key)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["updated_datetime"].endswith("Z")
    assert scenario.post("approve", lookup, role="host", key=key).json() == response.json()
    response_error(scenario.post("decline", lookup, role="host", key=key), 409, "IDEMPOTENCY_KEY_REUSED")
    response_error(scenario.post("approve", lookup, role="host"), 409, "INVALID_STATUS_TRANSITION")
    assert scenario.state(lookup) == (Status.APPROVED, 2, 3)
    assert [event.event_type for event, _ in scenario.publisher.events] == ["booking.approved"]


@mysql
def test_decline_and_cancel_release_holds(scenario):
    lookup = scenario.seed()
    declined = scenario.post("decline", {**lookup, "reason": "Maintenance"}, role="host")
    assert declined.status_code == 200, declined.text
    assert scenario.state(lookup) == (Status.DECLINED, 0, 3)
    response_error(scenario.post("cancel", lookup), 409, "INVALID_STATUS_TRANSITION")
    lookup = scenario.seed(target=Status.APPROVED)
    response_error(scenario.post("cancel", lookup, role="host"), 422, "VALIDATION_ERROR")
    cancelled = scenario.post("cancel", lookup)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["data"]["cancelled_by"] == f"guest:{scenario.guest_id}"
    assert scenario.state(lookup) == (Status.CANCELLED, 0, 4)
    lookup = scenario.seed()
    cancelled = scenario.post("cancel", {**lookup, "cancellation_reason": "Maintenance"}, role="host")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["data"]["cancelled_by"] == f"host:{scenario.host_id}"
    assert scenario.state(lookup) == (Status.CANCELLED, 0, 3)


@mysql
def test_cancellation_window(scenario):
    lookup = scenario.seed(start=0, end=2)
    response_error(scenario.post("cancel", lookup), 409, "CANCELLATION_WINDOW_CLOSED")
    assert scenario.state(lookup) == (Status.PENDING_HOST, 2, 2)


@mysql
def test_failed_event_acceptance_rolls_back_all_writes(scenario):
    scenario.publisher.fail = True
    request_key, decline_key = str(uuid4()), str(uuid4())
    response_error(scenario.post("request", booking_body(scenario.property_id), key=request_key),
                   503, "BROKER_UNAVAILABLE")
    lookup = scenario.seed()
    response_error(scenario.post("decline", lookup, role="host", key=decline_key), 503, "BROKER_UNAVAILABLE")
    assert scenario.state(lookup) == (Status.PENDING_HOST, 2, 2)
    with get_session_factory()() as session:
        assert session.get(IdempotencyKey, request_key) is None
        assert session.get(IdempotencyKey, decline_key) is None


@mysql
def test_parallel_retries_use_one_transactional_outcome(scenario):
    lookup, key = scenario.seed(), str(uuid4())
    gate = Barrier(2)

    def approve():
        gate.wait(timeout=5)
        return scenario.post("approve", lookup, role="host", key=key)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(approve)
        second = executor.submit(approve)
        responses = first.result(timeout=10), second.result(timeout=10)
    assert [result.status_code for result in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert len(scenario.publisher.events) == 1
    assert scenario.state(lookup) == (Status.APPROVED, 2, 3)
    with get_session_factory()() as session:
        record = repo.get_idempotency_record(session, key)
        assert record.http_status == 200 and record.response_body == responses[0].json()


@mysql
def test_independent_status_commands_cannot_both_change_the_reservation(scenario):
    lookup = scenario.seed()
    gate = Barrier(2)

    def post(route):
        gate.wait(timeout=5)
        return scenario.post(route, lookup, role="host")

    with ThreadPoolExecutor(max_workers=2) as pool:
        approve = pool.submit(post, "approve")
        decline = pool.submit(post, "decline")
        responses = [approve.result(timeout=10), decline.result(timeout=10)]
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response for response in responses if response.status_code == 200).json()["data"]["status"]
    assert scenario.state(lookup) == (Status(winner), 2 if winner == "approved" else 0, 3)
    assert len(scenario.publisher.events) == 1


@mysql
def test_expired_http_key_can_be_reused(scenario):
    key = str(uuid4())
    body = booking_body(scenario.property_id)
    first = scenario.post("request", body, key=key)
    assert first.status_code == 202, first.text
    with get_session_factory().begin() as session:
        session.get(IdempotencyKey, key).expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    again = scenario.post("request", {**body, "guest_count": 3}, key=key)
    assert again.status_code == 202, again.text
    assert first.json()["data"]["reservation_id"] != again.json()["data"]["reservation_id"]
    assert len(scenario.publisher.events) == 2


def test_property_transport_timeout_is_unavailable(monkeypatch):
    def timeout(*_args, **_kwargs):
        raise httpx.ReadTimeout("isolated transport timeout")

    monkeypatch.setattr(httpx, "post", timeout)
    with pytest.raises(AppError) as caught:
        HttpPropertyClient("http://property:8111").get(2001, bearer="Bearer test", trace_id="trace")
    assert (caught.value.status_code, caught.value.code) == (503, "PROPERTY_SERVICE_UNAVAILABLE")


@mysql
def test_request_preserves_supplied_ai_trace(scenario):
    trace_id, key = str(uuid4()), str(uuid4())
    scenario.keys.append(key)
    response = scenario.client.post(
        PREFIX + "request", json=booking_body(scenario.property_id), headers={
            **token(scenario.guest_id, "guest"), "Idempotency-Key": key, "X-Trace-ID": trace_id,
        },
    )
    assert response.status_code == 202
    assert response.json()["data"]["trace_id"] == trace_id
    assert scenario.publisher.events[0][0].trace_id == trace_id


@mysql
@pytest.mark.parametrize("status", list(Status))
def test_messaging_reservation_lookup_contract(scenario, status):
    """Messaging forwards the caller JWT and a UUID, without a mutation header."""
    if status == Status.PROCESSING:
        reply = scenario.post("request", booking_body(scenario.property_id))
        assert reply.status_code == 202
        lookup = {"reservation_id": reply.json()["data"]["reservation_id"]}
    elif status == Status.REJECTED:
        identifier, trace_id = uuid4(), uuid4()
        with get_session_factory().begin() as session:
            row = repo.create_processing_request(
                session, identifier, BookingRequest.model_validate(booking_body(scenario.property_id)),
                guest_id=scenario.guest_id, actor_id=f"guest:{scenario.guest_id}", trace_id=trace_id,
            )
            row.host_id = scenario.host_id
            repo.change_reservation_status(
                session, identifier, status, actor_id="service:booking-worker", trace_id=trace_id,
                reason="DATES_UNAVAILABLE",
            )
        lookup = {"reservation_id": str(identifier)}
    else:
        lookup = scenario.seed(target=status)

    for role in ("guest", "host"):
        response = scenario.post("get", lookup, role=role)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["reservation_id"] == lookup["reservation_id"]
        assert data["property"]["property_id"] == scenario.property_id
        assert data["guest_id"] == scenario.guest_id
        assert data["host_id"] == scenario.host_id
        assert data["status"] == status.value
        assert scenario.post("get", lookup, role=role, other=True).status_code == 403
