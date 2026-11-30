"""Per-user rate limit on /api/v1 routes (API doc 2.6)."""
from types import SimpleNamespace

import pytest

from app.main import app
from app.services import rate_limit
from app.services.rate_limit import RateLimiter, get_rate_limiter

from .conftest import TEST_GUEST, token

G = token("guest", TEST_GUEST)
# A fixed clock 59.9 s into a minute: without it a test that crosses a minute boundary starts a new window
# and fails at random. The limiter keeps its fixed one-minute window.
FIXED_NOW = 1_800_000_000 - (1_800_000_000 % 60) + 59.9


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: FIXED_NOW))


def limit(redis_fake, n):
    app.dependency_overrides[get_rate_limiter] = lambda: RateLimiter(redis_fake, n)


def search(client, who=G):
    return client.post("/api/v1/properties/search", json={"location": "Nowhere"}, headers=who)


def test_under_limit_200_and_window_key(client, redis_fake):
    limit(redis_fake, 5)
    assert all(search(client).status_code == 200 for _ in range(5))
    [key] = [k for k in redis_fake.store if k.startswith("ratelimit:")]
    assert key.startswith(f"ratelimit:guest:{TEST_GUEST}:") and redis_fake.store[key] == "5"
    assert redis_fake.ttl[key] == 60


def test_over_limit_429_shared_format(client, redis_fake):
    limit(redis_fake, 3)
    for _ in range(3):
        assert search(client).status_code == 200
    r = search(client)
    assert r.status_code == 429
    body = r.json()
    assert body["error"]["code"] == "RATE_LIMITED"
    assert 1 <= body["error"]["fields"]["retry_after_seconds"] <= 61
    assert set(body["meta"]) == {"request_id", "trace_id"} and r.headers["X-Trace-ID"] == body["meta"]["trace_id"]
    # every /api/v1 route shares the same per-user budget
    r = client.post("/api/v1/properties/get", json={"property_id": 1}, headers=G)
    assert r.status_code == 429


def test_limit_is_per_user(client, redis_fake):
    limit(redis_fake, 2)
    for _ in range(3):
        search(client)
    assert search(client).status_code == 429
    assert search(client, token("guest", TEST_GUEST + 1)).status_code == 200
    assert search(client, token("host", TEST_GUEST)).status_code == 200      # different actor (host:99001)


def test_disabled_with_zero(client, redis_fake):
    limit(redis_fake, 0)
    assert all(search(client).status_code == 200 for _ in range(150))
    assert not any(k.startswith("ratelimit:") for k in redis_fake.store)


def test_default_100_per_minute(client, redis_fake):
    codes = [search(client).status_code for _ in range(101)]
    assert codes[:100] == [200] * 100 and codes[100] == 429


def test_fixed_window_resets_at_the_minute(redis_fake):
    """Regression: the 101st request is refused in the same window and allowed in the next one."""
    from shared.errors import AppError
    lim = RateLimiter(redis_fake, 100)
    for _ in range(100):
        lim.hit("guest:7", now=FIXED_NOW)
    with pytest.raises(AppError):
        lim.hit("guest:7", now=FIXED_NOW)
    lim.hit("guest:7", now=FIXED_NOW + 0.2)          # next minute: new window


def test_redis_down_requests_allowed(client, redis_fake):
    limit(redis_fake, 1)
    redis_fake.down = True
    assert all(search(client).status_code == 200 for _ in range(5))


def test_no_token_not_counted_401(client, redis_fake):
    limit(redis_fake, 1)
    for _ in range(3):
        assert client.post("/api/v1/properties/search", json={}).status_code == 401
        assert client.post("/api/v1/properties/search", json={},
                           headers={"Authorization": "Bearer junk"}).status_code == 401
    assert not any(k.startswith("ratelimit:") for k in redis_fake.store)


def test_media_and_health_exempt(client, redis_fake, make_property, pool_files):
    limit(redis_fake, 1)
    pool_files("cabin_05.jpg")
    pid = make_property(photos=["cabin_05.jpg"])
    for _ in range(5):
        assert client.get(f"/media/properties/{pid}/1.jpg", headers=G).status_code == 200
        assert client.get("/health", headers=G).status_code == 200
    assert not any(k.startswith("ratelimit:") for k in redis_fake.store)


@pytest.mark.parametrize("seconds,expected", [(0.0, 61), (59.5, 1)])
def test_retry_after_counts_to_window_end(redis_fake, seconds, expected):
    from shared.errors import AppError
    lim = RateLimiter(redis_fake, 1)
    base = 1_800_000_000 - (1_800_000_000 % 60)
    lim.hit("guest:1", now=base + seconds)
    with pytest.raises(AppError) as exc:
        lim.hit("guest:1", now=base + seconds)
    assert exc.value.fields["retry_after_seconds"] == expected
