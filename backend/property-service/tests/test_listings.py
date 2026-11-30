"""create / update / delete / byHost (API doc 7.1, 7.2, 16)."""
from datetime import date, timedelta

import pytest
from sqlalchemy import text

from .conftest import OTHER_HOST, TEST_GUEST, TEST_HOST, token

H, H2, G = token("host", TEST_HOST), token("host", OTHER_HOST), token("guest", TEST_GUEST)
TODAY = date.today()


def body(**over):
    b = {"title": "Sunny 2BR near Downtown Testville", "description": "Quiet two-bedroom apartment.",
         "property_type": "apartment",
         "address": {"line1": "101 Market St", "city": "Testville Create", "state": "CA", "postal_code": "95113",
                     "country": "USA"},
         "location": {"lat": 37.3352, "lng": -121.893}, "capacity": 4, "bedrooms": 2, "bathrooms": 1.5,
         "amenities": ["wifi", "kitchen", "parking"], "nightly_price": "189.00", "cleaning_fee": "60.00",
         "currency": "USD", "status": "active", "photos": ["apartment_01.jpg", "apartment_03.jpg"]}
    b.update(over)
    return b


@pytest.fixture
def create(client, created_ids, pool_files):
    pool_files("apartment_01.jpg", "apartment_03.jpg", "house_02.jpg")

    def _create(who=H, **over):
        r = client.post("/api/v1/properties/create", json=body(**over), headers=who)
        if r.status_code == 201:
            created_ids.append(r.json()["data"]["property_id"])
        return r
    return _create


# ---------- create ----------

def test_create_201_shape_event_and_epoch(create, client, publisher, redis_fake):
    r = create()
    assert r.status_code == 201
    d = r.json()["data"]
    assert list(d) == ["property_id", "host_id", "status", "version", "created_datetime"]
    assert (d["host_id"], d["status"], d["version"]) == (TEST_HOST, "active", 1)
    assert d["created_datetime"].endswith("Z")
    [ev] = publisher.of("property.created")
    assert ev["key"] == str(d["property_id"])
    assert ev["env"].payload == {"property_id": d["property_id"], "host_id": TEST_HOST, "city": "Testville Create",
                                 "property_type": "apartment", "nightly_price": "189.00", "capacity": 4,
                                 "status": "active"}
    assert ev["env"].actor_id == f"host:{TEST_HOST}"
    assert redis_fake.store["search_epoch"] == "2"          # 1 from the startup flush, +1 here
    got = client.post("/api/v1/properties/get", json={"property_id": d["property_id"]}, headers=H).json()["data"]
    assert got["rating"] is None and got["review_count"] == 0 and got["bathrooms"] == 1.5
    assert got["photos"] == [{"position": 1, "url": f"/media/properties/{d['property_id']}/1.jpg"},
                             {"position": 2, "url": f"/media/properties/{d['property_id']}/2.jpg"}]
    assert got["address"]["line1"] == "101 Market St"


def test_create_minimal_defaults_and_draft(client, created_ids):
    b = body(status="draft")
    for k in ("amenities", "photos", "cleaning_fee", "currency"):
        b.pop(k)
    r = client.post("/api/v1/properties/create", json=b, headers=H)
    assert r.status_code == 201 and r.json()["data"]["status"] == "draft"
    pid = r.json()["data"]["property_id"]
    created_ids.append(pid)
    got = client.post("/api/v1/properties/get", json={"property_id": pid}, headers=H).json()["data"]
    assert (got["cleaning_fee"], got["currency"], got["amenities"], got["photos"]) == ("0.00", "USD", [], [])


def test_create_host_id_from_token_never_body(create):
    assert create(host_id=999).status_code == 422          # unknown field rejected


@pytest.mark.parametrize("who", [G, token("admin", 1)])
def test_create_wrong_role_403(create, who):
    r = create(who=who)
    assert r.status_code == 403 and r.json()["error"]["code"] == "ROLE_FORBIDDEN"


def test_create_401(client):
    assert client.post("/api/v1/properties/create", json=body()).status_code == 401


@pytest.mark.parametrize("over,field", [
    ({"title": "Tiny"}, "title"), ({"title": "x" * 121}, "title"), ({"description": "x" * 5001}, "description"),
    ({"property_type": "villa"}, "property_type"), ({"capacity": 0}, "capacity"), ({"capacity": 17}, "capacity"),
    ({"bedrooms": 21}, "bedrooms"), ({"bathrooms": 1.25}, "bathrooms"), ({"bathrooms": 21}, "bathrooms"),
    ({"nightly_price": "9.99"}, "nightly_price"), ({"nightly_price": "10000.01"}, "nightly_price"),
    ({"cleaning_fee": "1000.01"}, "cleaning_fee"),
    ({"currency": "EUR"}, "currency"), ({"status": "inactive"}, "status"), ({"status": "deleted"}, "status"),
    ({"amenities": ["wifi", "wifi"]}, "amenities"), ({"amenities": ["sauna"]}, "amenities.0"),
    ({"photos": ["../../etc/passwd"]}, "photos"), ({"photos": ["cabin_99.jpg"]}, "photos"),
    ({"location": {"lat": 91, "lng": 0}}, "location.lat"),
    ({"address": {"line1": "1 A St", "city": "X", "state": "California", "postal_code": "95113"}}, "address.state"),
])
def test_create_validation_422(create, over, field):
    r = create(**over)
    assert r.status_code == 422, over
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert any(k.startswith(field) for k in r.json()["error"]["fields"]), r.json()["error"]["fields"]


def test_create_broker_down_503_nothing_stored(create, publisher, engine):
    publisher.fail = True
    with engine.connect() as c:
        before = c.execute(text("SELECT COUNT(*) FROM properties WHERE city = 'Testville Create'")).scalar()
    r = create()
    assert r.status_code == 503 and r.json()["error"]["code"] == "BROKER_UNAVAILABLE"
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM properties WHERE city = 'Testville Create'")).scalar() == before


# ---------- update ----------

def upd(client, who=H, **b):
    return client.post("/api/v1/properties/update", json=b, headers=who)


def test_update_success_version_event_and_cache(client, make_property, publisher, redis_fake):
    pid = make_property()
    client.post("/api/v1/properties/get", json={"property_id": pid}, headers=G)          # cache it
    assert f"property:{pid}" in redis_fake.store
    r = upd(client, property_id=pid, version=1, nightly_price="175.00",
            amenities=["wifi", "kitchen", "parking", "workspace"])
    assert r.status_code == 200
    d = r.json()["data"]
    assert list(d) == ["property_id", "version", "updated_datetime"] and d["version"] == 2
    [ev] = publisher.of("property.updated")
    assert ev["key"] == str(pid)
    assert ev["env"].payload == {"property_id": pid, "host_id": TEST_HOST, "version": 2,
                                 "changed_fields": ["nightly_price", "amenities"], "nightly_price": "175.00",
                                 "amenities": ["kitchen", "parking", "wifi", "workspace"]}
    assert f"property:{pid}" not in redis_fake.store                                      # invalidated
    g = client.post("/api/v1/properties/get", json={"property_id": pid}, headers=G)
    assert g.headers["X-Cache"] == "MISS" and g.json()["data"]["nightly_price"] == "175.00"
    assert g.json()["data"]["version"] == 2


def test_update_status_and_other_fields(client, make_property, publisher, pool_files):
    pool_files("house_02.jpg")
    pid = make_property()
    r = upd(client, property_id=pid, version=1, status="inactive", title="Renamed test listing",
            address={"line1": "2 New St", "city": "Testville Moved", "state": "CA", "postal_code": "95014"},
            location={"lat": 37.3, "lng": -122.0}, bathrooms=2.5, photos=["house_02.jpg"])
    assert r.status_code == 200
    p = publisher.of("property.updated")[0]["env"].payload
    assert p["changed_fields"] == ["title", "bathrooms", "status", "address", "location", "photos"]
    assert p["status"] == "inactive" and "nightly_price" not in p and "amenities" not in p
    got = client.post("/api/v1/properties/get", json={"property_id": pid}, headers=H).json()["data"]
    assert (got["status"], got["address"]["city"], got["bathrooms"]) == ("inactive", "Testville Moved", 2.5)
    assert got["photos"] == [{"position": 1, "url": f"/media/properties/{pid}/1.jpg"}]


def test_update_no_change_keeps_version_no_event(client, make_property, publisher):
    pid = make_property()
    r = upd(client, property_id=pid, version=1, nightly_price="189.00")
    assert r.status_code == 200 and r.json()["data"]["version"] == 1
    assert publisher.of("property.updated") == []


def test_update_stale_version_409_with_current_version(client, make_property):
    pid = make_property()
    assert upd(client, property_id=pid, version=1, nightly_price="150.00").status_code == 200
    r = upd(client, property_id=pid, version=1, nightly_price="140.00")
    assert r.status_code == 409 and r.json()["error"]["code"] == "VERSION_CONFLICT"
    assert r.json()["error"]["fields"] == {"current_version": 2}


@pytest.mark.parametrize("field,value", [("host_id", 9002), ("rating", "5.00"), ("review_count", 3),
                                         ("created_datetime", "2026-01-01T00:00:00Z")])
def test_update_not_editable_422(client, make_property, field, value):
    pid = make_property()
    r = upd(client, property_id=pid, version=1, **{field: value})
    assert r.status_code == 422 and r.json()["error"]["code"] == "FIELD_NOT_EDITABLE"
    assert r.json()["error"]["fields"] == {field: "This field is not editable."}


def test_update_validation_errors(client, make_property):
    pid = make_property()
    for b in ({"status": "deleted"}, {"nightly_price": "5.00"}, {"unknown": 1}, {"title": None}):
        r = upd(client, property_id=pid, version=1, **b)
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR", b
    assert upd(client, property_id=pid, nightly_price="150.00").status_code == 422   # version required


def test_update_authz(client, make_property):
    pid = make_property()
    r = upd(client, who=H2, property_id=pid, version=1, title="Other host edit")
    assert r.status_code == 403 and r.json()["error"]["code"] == "NOT_PROPERTY_OWNER"
    r = upd(client, who=G, property_id=pid, version=1, title="Guest edit attempt")
    assert r.status_code == 403 and r.json()["error"]["code"] == "ROLE_FORBIDDEN"
    r = upd(client, property_id=999999999, version=1, title="Missing listing")
    assert r.status_code == 404 and r.json()["error"]["code"] == "PROPERTY_NOT_FOUND"
    deleted = make_property(status="deleted")
    assert upd(client, property_id=deleted, version=1, title="Deleted listing").status_code == 404


def test_update_broker_down_503_nothing_changed(client, make_property, publisher):
    pid = make_property()
    publisher.fail = True
    r = upd(client, property_id=pid, version=1, nightly_price="150.00")
    assert r.status_code == 503 and r.json()["error"]["code"] == "BROKER_UNAVAILABLE"
    d = client.post("/api/v1/properties/get", json={"property_id": pid}, headers=H).json()["data"]
    assert (d["nightly_price"], d["version"]) == ("189.00", 1)


# ---------- delete ----------

def dele(client, pid, who=H):
    return client.post("/api/v1/properties/delete", json={"property_id": pid}, headers=who)


def test_delete_204_soft_delete_event_hidden_everywhere(client, make_property, publisher, engine, redis_fake):
    pid = make_property()
    with engine.begin() as c:
        c.execute(text("INSERT INTO saved_properties (guest_id, property_id) VALUES (:g, :p)"),
                  {"g": TEST_GUEST, "p": pid})
    r = dele(client, pid)
    assert r.status_code == 204 and r.content == b""
    with engine.connect() as c:
        assert c.execute(text("SELECT status FROM properties WHERE property_id=:p"), {"p": pid}).scalar() == "deleted"
        assert c.execute(text("SELECT COUNT(*) FROM saved_properties WHERE property_id=:p"), {"p": pid}).scalar() == 1
    [ev] = publisher.of("property.deleted")
    assert ev["key"] == str(pid) and set(ev["env"].payload) == {"property_id", "host_id", "deleted_datetime"}
    assert client.post("/api/v1/properties/get", json={"property_id": pid}, headers=H).status_code == 404
    assert client.post("/api/v1/properties/saved", json={}, headers=G).json()["data"]["total"] == 0
    assert dele(client, pid).status_code == 404


@pytest.mark.parametrize("status", ["held", "booked"])
def test_delete_with_future_reservation_409(client, make_property, status):
    pid = make_property(blocks=[{"start_date": TODAY + timedelta(days=3), "end_date": TODAY + timedelta(days=5),
                                 "status": status, "source": "booking"}])
    r = dele(client, pid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "PROPERTY_HAS_UPCOMING_RESERVATIONS"


def test_delete_allowed_with_past_booking_or_host_block(client, make_property):
    pid = make_property(blocks=[
        {"start_date": TODAY - timedelta(days=10), "end_date": TODAY - timedelta(days=8), "status": "booked",
         "source": "booking"},
        {"start_date": TODAY + timedelta(days=3), "end_date": TODAY + timedelta(days=5), "status": "blocked",
         "source": "host"}])
    assert dele(client, pid).status_code == 204


def test_delete_authz(client, make_property):
    pid = make_property()
    assert dele(client, pid, H2).json()["error"]["code"] == "NOT_PROPERTY_OWNER"
    assert dele(client, pid, G).json()["error"]["code"] == "ROLE_FORBIDDEN"
    assert dele(client, 999999999).json()["error"]["code"] == "PROPERTY_NOT_FOUND"


def test_delete_broker_down_nothing_stored(client, make_property, publisher):
    pid = make_property()
    publisher.fail = True
    assert dele(client, pid).status_code == 503
    assert client.post("/api/v1/properties/get", json={"property_id": pid}, headers=H).status_code == 200


# ---------- byHost ----------

def by_host(client, who=H, **b):
    return client.post("/api/v1/properties/byHost", json=b, headers=who)


def test_by_host_scope_statuses_and_shape(client, make_property):
    city = make_property.city
    a = make_property(title="Downtown loft one", status="active")
    b = make_property(title="Uptown draft two", status="draft")
    c = make_property(title="Downtown inactive three", status="inactive")
    make_property(title="Deleted one", status="deleted")
    make_property(title="Other host listing", host_id=OTHER_HOST)
    r = by_host(client, city=city.upper())
    d = r.json()["data"]
    assert set(i["property_id"] for i in d["items"]) == {a, b, c} and d["total"] == 3
    assert list(d["items"][0]) == ["property_id", "title", "status", "nightly_price", "rating", "review_count",
                                   "upcoming_booked_nights", "version"]
    assert {i["property_id"] for i in by_host(client, city=city, q="downtown").json()["data"]["items"]} == {a, c}
    assert {i["property_id"] for i in by_host(client, city=city, status=["draft"]).json()["data"]["items"]} == {b}


def test_by_host_upcoming_booked_nights(client, make_property):
    pid = make_property(blocks=[
        {"start_date": TODAY - timedelta(days=2), "end_date": TODAY + timedelta(days=2), "status": "booked",
         "source": "booking"},                                    # 2 nights from today on
        {"start_date": TODAY + timedelta(days=10), "end_date": TODAY + timedelta(days=14), "status": "booked",
         "source": "booking"},                                    # 4
        {"start_date": TODAY + timedelta(days=20), "end_date": TODAY + timedelta(days=23), "status": "held",
         "source": "booking"},                                    # held: not counted
        {"start_date": TODAY - timedelta(days=9), "end_date": TODAY - timedelta(days=7), "status": "booked",
         "source": "booking"}])                                   # past: not counted
    item = by_host(client, city=make_property.city).json()["data"]["items"][0]
    assert item["property_id"] == pid and item["upcoming_booked_nights"] == 6


def test_by_host_pagination_and_errors(client, make_property):
    for i in range(3):
        make_property(title=f"Paged listing {i}")
    d = by_host(client, city=make_property.city, page=2, page_size=2).json()["data"]
    assert (len(d["items"]), d["total"], d["total_pages"]) == (1, 3, 2)
    r = by_host(client, status=["deleted"])
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_FILTER"
    assert by_host(client, foo=1).json()["error"]["code"] == "INVALID_FILTER"
    assert by_host(client, G).json()["error"]["code"] == "ROLE_FORBIDDEN"
    assert client.post("/api/v1/properties/byHost", json={}).status_code == 401


def test_invalid_envelope_never_published_500(client, make_property, publisher, monkeypatch, engine):
    """API doc 3.2: an envelope that fails validation is never published; the API returns 500 and stores nothing."""
    from shared.kafka import EnvelopeValidationError

    def reject(topic, envelope, key):
        raise EnvelopeValidationError("event_type must equal the topic name")
    monkeypatch.setattr(publisher, "publish", reject)
    pid = make_property()
    r = upd(client, property_id=pid, version=1, nightly_price="150.00")
    assert r.status_code == 500 and r.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "Traceback" not in r.text
    with engine.connect() as c:
        assert c.execute(text("SELECT nightly_price FROM properties WHERE property_id=:p"), {"p": pid}).scalar() == 189
