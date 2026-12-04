"""Test setup.

* MySQL: the real Docker MySQL (FULLTEXT, CHECK constraints and row locking are MySQL features).
  Tests create their own listings (host_id 9001+, city "Testville ...") and delete them afterwards;
  the seed rows are never modified. Tests that need MySQL are skipped if it is unreachable.
* Redis: in-memory fake (can be switched to "down").
* Kafka: recording fake publisher.
* user-service: fake host directory.
"""
import os
import tempfile
import uuid
from datetime import datetime
from decimal import Decimal

os.environ.setdefault("JWT_SECRET", "test-secret-0123456789-test-secret")
_POOL = tempfile.mkdtemp(prefix="g1-pool-")
os.environ["PROPERTY_MEDIA_POOL"] = _POOL
os.environ["PROPERTY_WS_NOTIFIER"] = "0"   # tests push events through the hub directly

import fnmatch  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.cache.redis_cache import PropertyCache, get_cache  # noqa: E402
from app.database.connection import get_mysql_engine  # noqa: E402
from app.database.session import session_factory  # noqa: E402
from app.kafka.producer import BrokerUnavailable, get_publisher  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AvailabilityBlock, Property, PropertyAmenity, PropertyPhoto  # noqa: E402
from app.services.hosts import get_host_directory  # noqa: E402
from app.services.rate_limit import RateLimiter, get_rate_limiter  # noqa: E402
from shared.auth import create_access_token  # noqa: E402

TEST_HOST, OTHER_HOST = 9001, 9002
TEST_GUEST, OTHER_GUEST = 99001, 99002
POOL_DIR = _POOL


# ---------- fakes ----------

class FakeRedis:
    """Enough of redis-py for PropertyCache. down=True makes every call fail like a stopped server."""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.ttl: dict[str, int] = {}
        self.down = False
        self.calls: list[str] = []

    def _check(self, op):
        self.calls.append(op)
        if self.down:
            import redis
            raise redis.ConnectionError("Error 61 connecting to localhost:6381. Connection refused.")

    def get(self, k):
        self._check("get")
        return self.store.get(k)

    def set(self, k, v, ex=None):
        self._check("set")
        self.store[k] = v
        if ex:
            self.ttl[k] = ex
        return True

    def delete(self, *keys):
        self._check("delete")
        n = 0
        for k in keys:
            n += self.store.pop(k, None) is not None
            self.ttl.pop(k, None)
        return n

    def expire(self, k, seconds):
        self._check("expire")
        self.ttl[k] = seconds
        return k in self.store

    def incr(self, k):
        self._check("incr")
        self.store[k] = str(int(self.store.get(k, "0")) + 1)
        return int(self.store[k])

    def mget(self, keys):
        self._check("mget")
        return [self.store.get(k) for k in keys]

    def eval(self, script, numkeys, *args):
        """Only SET_IF_UNCHANGED is used (its Lua runs on real Redis in test_cache_consistency)."""
        self._check("eval")
        counter, key, expected, value, ttl = args
        if (self.store.get(counter) or "") != expected:
            return 0
        self.store[key] = value
        self.ttl[key] = int(ttl)
        return 1

    def scan_iter(self, match="*", count=None):
        self._check("scan")
        return [k for k in list(self.store) if fnmatch.fnmatch(k, match)]


class FakePublisher:
    def __init__(self):
        self.events: list[dict] = []
        self.fail = False

    def publish(self, topic, envelope, key):
        if self.fail:
            raise BrokerUnavailable("broker down")
        assert envelope.event_type == topic
        self.events.append({"topic": topic, "key": key, "env": envelope})

    def of(self, topic):
        return [e for e in self.events if e["topic"] == topic]


class FakeHosts:
    def __init__(self):
        self.down = False
        self.calls = 0

    def lookup(self, host_id, trace_id=None):
        self.calls += 1
        if self.down:
            return None
        return {"host_id": host_id, "name": f"Host {host_id}", "verification_status": "verified"}


# ---------- fixtures ----------

BOOKING_SQL = Path(__file__).resolve().parents[3] / "database/mysql/04_bookings.sql"


def _ensure_booking_tables(eng) -> None:
    """availability/update reads reservation_nights (booking-owned). On a volume made without the booking
    migrations, apply 04_bookings.sql (every statement is CREATE TABLE IF NOT EXISTS)."""
    with eng.connect() as c:
        if c.execute(text("SHOW TABLES LIKE 'reservation_nights'")).first():
            return
    sql = "\n".join(l for l in BOOKING_SQL.read_text().splitlines() if not l.lstrip().startswith("--"))
    with eng.begin() as c:
        for stmt in filter(str.strip, sql.split(";")):
            c.execute(text(stmt))


@pytest.fixture(scope="session")
def engine():
    eng = get_mysql_engine()
    try:
        with eng.connect() as c:
            c.execute(text("SELECT 1 FROM properties LIMIT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"MySQL with the property schema is not reachable ({exc.__class__.__name__}); "
                    "run ./scripts/infra.sh up and scripts/load_property_seed.py")
    _ensure_booking_tables(eng)
    yield eng
    # Test listings are hard-deleted, but their IDs advanced the counter: set it back to MAX(property_id) + 1
    # (241 on the plain seed) so the next real listing has no gap. MAX() comes from the remaining rows.
    with eng.begin() as c:
        nxt = c.execute(text("SELECT COALESCE(MAX(property_id), 0) + 1 FROM properties")).scalar()
        c.execute(text(f"ALTER TABLE properties AUTO_INCREMENT = {int(nxt)}"))
        nxt = c.execute(text("SELECT COALESCE(MAX(availability_id), 0) + 1 FROM availability_blocks")).scalar()
        c.execute(text(f"ALTER TABLE availability_blocks AUTO_INCREMENT = {int(nxt)}"))


@pytest.fixture
def redis_fake():
    return FakeRedis()


@pytest.fixture(autouse=True)
def _no_pending_invalidations():
    """Invalidations remembered while the fake Redis was "down" are process-wide: never leak them between tests."""
    from app.cache.invalidation import clear_pending
    clear_pending()
    yield
    clear_pending()


@pytest.fixture
def publisher():
    return FakePublisher()


@pytest.fixture
def hosts():
    return FakeHosts()


@pytest.fixture
def client(engine, redis_fake, publisher, hosts):
    app.dependency_overrides[get_cache] = lambda: PropertyCache(redis_fake)
    app.dependency_overrides[get_publisher] = lambda: publisher
    app.dependency_overrides[get_host_directory] = lambda: hosts
    app.dependency_overrides[get_rate_limiter] = lambda: RateLimiter(redis_fake, 100)
    with TestClient(app) as c:      # startup flushes the (fake) cache: search_epoch is 1 afterwards
        yield c
    app.dependency_overrides.clear()


def token(role: str, user_id) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user_id, role)}"}


@pytest.fixture
def created_ids(engine):
    """IDs of listings created through the API in a test; hard-deleted afterwards."""
    ids: list[int] = []
    yield ids
    if ids:
        with engine.begin() as c:
            for pid in ids:
                c.execute(text("DELETE FROM saved_properties WHERE property_id = :p"), {"p": pid})
                c.execute(text("DELETE FROM properties WHERE property_id = :p"), {"p": pid})


@pytest.fixture
def pool_files():
    """Write stand-in pool files into the test pool folder (the real pool is checked by test_seed)."""
    def _write(*names):
        for n in names:
            (Path(POOL_DIR) / n).write_bytes(b"\xff\xd8\xff\xe0test\xff\xd9")
    return _write


@pytest.fixture
def make_property(engine):
    """Insert a test listing; every listing made through this fixture is deleted afterwards."""
    created: list[int] = []
    tag = uuid.uuid4().hex[:8]

    def _make(**over):
        amenities = over.pop("amenities", ["wifi", "kitchen", "parking"])
        photos = over.pop("photos", ["apartment_01.jpg"])
        blocks = over.pop("blocks", [])
        values = dict(
            host_id=TEST_HOST, title="Test listing for automated checks", description="Quiet test home.",
            property_type="apartment", address_line1="1 Test St", city=f"Testville {tag}", state="CA",
            postal_code="95113", country="USA", latitude=Decimal("37.335200"), longitude=Decimal("-121.893000"),
            capacity=4, bedrooms=2, bathrooms=Decimal("1.5"), nightly_price=Decimal("189.00"),
            cleaning_fee=Decimal("60.00"), currency="USD", status="active", rating=Decimal("4.70"),
            review_count=23, version=1, availability_version=1, created_datetime=datetime(2026, 11, 2, 18, 30))
        values.update(over)
        with session_factory()() as db, db.begin():
            p = Property(**values)
            p.amenities = [PropertyAmenity(amenity=a) for a in amenities]
            db.add(p)
            db.flush()
            p.photos = [PropertyPhoto(position=i, file_key=k, url=f"/media/properties/{p.property_id}/{i}.jpg")
                        for i, k in enumerate(photos, start=1)]
            for b in blocks:
                db.add(AvailabilityBlock(property_id=p.property_id, **b))
            pid = p.property_id
        created.append(pid)
        return pid

    _make.city = f"Testville {tag}"
    yield _make
    if created:
        with engine.begin() as c:
            for pid in created:
                c.execute(text("DELETE FROM saved_properties WHERE property_id = :p"), {"p": pid})
                c.execute(text("DELETE FROM properties WHERE property_id = :p"), {"p": pid})
