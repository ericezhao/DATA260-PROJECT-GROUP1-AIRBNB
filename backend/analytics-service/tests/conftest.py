"""In-memory store, no Redis, no Kafka, no MongoDB."""
import os

os.environ.setdefault("JWT_SECRET", "test-secret-0123456789-test-secret")

import pytest
from fastapi.testclient import TestClient

import shared.auth.jwt_auth as jwt_auth
from app.main import app
from app.routes.analytics import get_store, safe_consumer_lag
from app.store import MemoryEventStore
from shared.auth import create_access_token


@pytest.fixture
def store():
    return MemoryEventStore()


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setattr(jwt_auth, "is_revoked", lambda jti: False)
    monkeypatch.setattr("app.routes.analytics.safe_consumer_lag", lambda bootstrap: [{"group": "booking-worker", "topic": "booking.requested", "lag": 0}])
    app.dependency_overrides[get_store] = lambda: store
    yield TestClient(app)
    app.dependency_overrides.clear()


def token(user_id, role):
    return create_access_token(user_id, role)


def auth(user_id, role):
    return {"Authorization": f"Bearer {token(user_id, role)}"}


@pytest.fixture
def guest_headers():
    return auth("1001", "guest")


@pytest.fixture
def host_headers():
    return auth("5", "host")


@pytest.fixture
def admin_headers():
    return auth("1", "admin")


@pytest.fixture
def service_headers():
    return auth("ingest", "service")
