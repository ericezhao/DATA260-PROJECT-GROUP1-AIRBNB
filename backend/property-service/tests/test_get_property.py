"""POST /api/v1/properties/get (API doc 7.1 + photos/host additions)."""
from datetime import date, timedelta

from .conftest import OTHER_GUEST, OTHER_HOST, TEST_GUEST, TEST_HOST, token

URL = "/api/v1/properties/get"
BASE = date.today() + timedelta(days=30)
D = lambda n: (BASE + timedelta(days=n)).isoformat()  # noqa: E731
DATES = {"check_in": D(0), "check_out": D(2)}

DOC_FIELDS = ["property_id", "title", "description", "property_type", "address", "location", "capacity", "bedrooms",
              "bathrooms", "amenities", "nightly_price", "cleaning_fee", "currency", "status", "rating",
              "review_count", "version", "created_datetime", "host", "is_saved", "available_for_dates",
              "price_estimate"]


def get(client, pid, who, **extra):
    return client.post(URL, json={"property_id": pid, **extra}, headers=who)


def test_guest_detail_with_dates_has_exact_doc_fields(client, make_property):
    pid = make_property()
    r = get(client, pid, token("guest", TEST_GUEST), **DATES)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"data", "meta"} and set(body["meta"]) == {"request_id", "trace_id"}
    d = body["data"]
    assert list(d) == DOC_FIELDS + ["photos"]
    assert d["address"] == {"city": d["address"]["city"], "state": "CA", "country": "USA"}
    assert d["location"] == {"lat": 37.3352, "lng": -121.893}
    assert (d["capacity"], d["bedrooms"], d["bathrooms"]) == (4, 2, 1.5)
    assert d["amenities"] == ["kitchen", "parking", "wifi"]
    assert (d["nightly_price"], d["cleaning_fee"], d["currency"]) == ("189.00", "60.00", "USD")
    assert (d["status"], d["rating"], d["review_count"], d["version"]) == ("active", "4.70", 23, 1)
    assert d["created_datetime"] == "2026-11-02T18:30:00Z"
    assert d["host"] == {"host_id": TEST_HOST, "name": f"Host {TEST_HOST}", "verification_status": "verified"}
    assert d["is_saved"] is False and d["available_for_dates"] is True
    assert d["price_estimate"] == {"nights": 2, "subtotal": "378.00", "cleaning_fee": "60.00",
                                   "total_before_fees": "438.00"}
    assert d["photos"] == [{"position": 1, "url": f"/media/properties/{pid}/1.jpg"}]


def test_without_dates_omits_availability_and_estimate(client, make_property):
    pid = make_property()
    d = get(client, pid, token("guest", TEST_GUEST)).json()["data"]
    assert "available_for_dates" not in d and "price_estimate" not in d


def test_price_maths_for_longer_stay_and_zero_fee(client, make_property):
    pid = make_property(nightly_price="99.99", cleaning_fee="0.00")
    d = get(client, pid, token("guest", TEST_GUEST), check_in=D(10), check_out=D(17)).json()["data"]
    assert d["price_estimate"] == {"nights": 7, "subtotal": "699.93", "cleaning_fee": "0.00",
                                   "total_before_fees": "699.93"}


def test_overlapping_block_makes_dates_unavailable(client, make_property):
    pid = make_property(blocks=[{"start_date": BASE + timedelta(days=1), "end_date": BASE + timedelta(days=4),
                                 "status": "blocked", "source": "host"}])
    assert get(client, pid, token("guest", TEST_GUEST), **DATES).json()["data"]["available_for_dates"] is False
    # check_out is exclusive: a stay ending on the block's start date is still available
    d = get(client, pid, token("guest", TEST_GUEST), check_in=D(-1), check_out=D(1)).json()["data"]
    assert d["available_for_dates"] is True


def test_owner_sees_full_address_non_owner_does_not(client, make_property):
    pid = make_property()
    owner = get(client, pid, token("host", TEST_HOST)).json()["data"]["address"]
    assert owner == {"line1": "1 Test St", "city": owner["city"], "state": "CA", "postal_code": "95113",
                     "country": "USA"}
    other = get(client, pid, token("host", OTHER_HOST)).json()["data"]["address"]
    assert set(other) == {"city", "state", "country"}


def test_guest_with_booked_block_sees_full_address(client, make_property):
    pid = make_property(blocks=[{"start_date": date(2026, 12, 1), "end_date": date(2026, 12, 3), "status": "booked",
                                 "source": "booking", "guest_id": TEST_GUEST,
                                 "reservation_id": "9b2f6c1e-3d4a-4f5b-8c7d-1e2f3a4b5c6d"}])
    assert "line1" in get(client, pid, token("guest", TEST_GUEST)).json()["data"]["address"]
    assert "line1" not in get(client, pid, token("guest", OTHER_GUEST)).json()["data"]["address"]


def test_draft_and_inactive_visible_only_to_owner(client, make_property):
    for status in ("draft", "inactive"):
        pid = make_property(status=status)
        assert get(client, pid, token("host", TEST_HOST)).status_code == 200
        for who in (token("guest", TEST_GUEST), token("host", OTHER_HOST), token("admin", 1)):
            r = get(client, pid, who)
            assert r.status_code == 404 and r.json()["error"]["code"] == "PROPERTY_NOT_FOUND"


def test_deleted_is_404_for_everyone_including_owner(client, make_property):
    pid = make_property(status="deleted")
    for who in (token("host", TEST_HOST), token("guest", TEST_GUEST)):
        r = get(client, pid, who)
        assert r.status_code == 404 and r.json()["error"]["code"] == "PROPERTY_NOT_FOUND"


def test_unknown_property_404(client):
    r = get(client, 999999999, token("guest", TEST_GUEST))
    assert r.status_code == 404 and r.json()["error"]["code"] == "PROPERTY_NOT_FOUND"


def test_without_token_401(client, make_property):
    pid = make_property()
    r = client.post(URL, json={"property_id": pid})
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHORIZED"
    r = client.post(URL, json={"property_id": pid}, headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401


def test_bad_date_ranges_422_invalid_date_range(client, make_property):
    pid = make_property()
    for dates in ({"check_in": D(2), "check_out": D(0)}, {"check_in": D(2), "check_out": D(2)},
                  {"check_in": D(2)}, {"check_out": D(2)}):
        r = get(client, pid, token("guest", TEST_GUEST), **dates)
        assert r.status_code == 422, dates
        assert r.json()["error"]["code"] == "INVALID_DATE_RANGE"
        assert r.json()["error"]["fields"]


def test_unknown_field_and_bad_types_422_validation(client):
    for body in ({"property_id": 1, "extra": True}, {"property_id": 0}, {"property_id": 1, "check_in": "18/12/2026",
                                                                      "check_out": "2026-12-20"}):
        r = client.post(URL, json=body, headers=token("guest", TEST_GUEST))
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_x_cache_miss_then_hit_and_ttl(client, make_property, redis_fake, hosts):
    pid = make_property()
    r1 = get(client, pid, token("guest", TEST_GUEST))
    r2 = get(client, pid, token("guest", TEST_GUEST))
    assert (r1.headers["X-Cache"], r2.headers["X-Cache"]) == ("MISS", "HIT")
    assert redis_fake.ttl[f"property:{pid}"] == 600
    assert hosts.calls == 1  # host fields are part of the cached detail
    a, b = r1.json()["data"], r2.json()["data"]
    assert a == b


def test_cache_is_shared_but_privacy_is_per_caller(client, make_property):
    pid = make_property()
    get(client, pid, token("host", TEST_HOST))                       # owner fills the cache
    r = get(client, pid, token("guest", TEST_GUEST))
    assert r.headers["X-Cache"] == "HIT"
    assert "line1" not in r.json()["data"]["address"]


def test_redis_down_bypass_still_200(client, make_property, redis_fake):
    pid = make_property()
    redis_fake.down = True
    r = get(client, pid, token("guest", TEST_GUEST), **DATES)
    assert r.status_code == 200 and r.headers["X-Cache"] == "BYPASS"
    assert r.json()["data"]["price_estimate"]["total_before_fees"] == "438.00"


def test_property_viewed_for_guest_payload_and_key(client, make_property, publisher):
    pid = make_property()
    r = client.post(URL, json={"property_id": pid, **DATES},
                    headers={**token("guest", TEST_GUEST), "X-Trace-ID": "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47"})
    assert r.status_code == 200
    [ev] = publisher.of("property.viewed")
    env = ev["env"]
    assert ev["key"] == str(pid)
    assert env.payload == {"property_id": pid, "guest_id": TEST_GUEST, "source": "detail",
                           "check_in": D(0), "check_out": D(2)}
    assert env.trace_id == "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47"
    assert env.source_service == "property-service" and env.actor_id == f"guest:{TEST_GUEST}"
    assert (env.entity.entity_type, env.entity.entity_id) == ("property", str(pid))
    assert env.idempotency_key.startswith(f"property.viewed:{pid}:")


def test_property_viewed_without_dates_omits_them(client, make_property, publisher):
    pid = make_property()
    get(client, pid, token("guest", TEST_GUEST))
    assert publisher.of("property.viewed")[0]["env"].payload == {"property_id": pid, "guest_id": TEST_GUEST,
                                                                 "source": "detail"}


def test_no_view_event_for_hosts(client, make_property, publisher):
    pid = make_property()
    get(client, pid, token("host", TEST_HOST))
    assert publisher.of("property.viewed") == []


def test_kafka_down_still_200(client, make_property, publisher):
    pid = make_property()
    publisher.fail = True
    assert get(client, pid, token("guest", TEST_GUEST)).status_code == 200


def test_user_service_down_host_fields_null_and_not_cached(client, make_property, hosts, redis_fake):
    pid = make_property()
    hosts.down = True
    r = get(client, pid, token("guest", TEST_GUEST))
    assert r.status_code == 200
    assert r.json()["data"]["host"] == {"host_id": TEST_HOST, "name": None, "verification_status": None}
    hosts.down = False
    r = get(client, pid, token("guest", TEST_GUEST))
    assert r.headers["X-Cache"] == "HIT"
    assert r.json()["data"]["host"]["name"] == f"Host {TEST_HOST}"   # retried, then cached


def test_is_saved_true_for_guest_who_saved(client, make_property, engine):
    from sqlalchemy import text
    pid = make_property()
    with engine.begin() as c:
        c.execute(text("INSERT INTO saved_properties (guest_id, property_id) VALUES (:g, :p)"),
                  {"g": TEST_GUEST, "p": pid})
    assert get(client, pid, token("guest", TEST_GUEST)).json()["data"]["is_saved"] is True
    assert get(client, pid, token("guest", OTHER_GUEST)).json()["data"]["is_saved"] is False


def test_photos_ordered_by_position(client, make_property):
    pid = make_property(photos=["house_03.jpg", "house_01.jpg", "house_07.jpg"])
    photos = get(client, pid, token("guest", TEST_GUEST)).json()["data"]["photos"]
    assert [p["position"] for p in photos] == [1, 2, 3]
    assert photos[2]["url"] == f"/media/properties/{pid}/3.jpg"


def _err(r):
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "INVALID_DATE_RANGE"
    return r.json()["error"]["fields"]


def test_past_check_in_422_names_check_in(client, make_property):
    pid = make_property()
    yesterday = date.today() - timedelta(days=1)
    fields = _err(get(client, pid, token("guest", TEST_GUEST), check_in=yesterday.isoformat(),
                      check_out=(yesterday + timedelta(days=2)).isoformat()))
    assert list(fields) == ["check_in"]


def test_today_check_in_allowed(client, make_property):
    pid = make_property()
    today = date.today()
    r = get(client, pid, token("guest", TEST_GUEST), check_in=today.isoformat(),
            check_out=(today + timedelta(days=1)).isoformat())
    assert r.status_code == 200 and r.json()["data"]["price_estimate"]["nights"] == 1


def test_31_nights_422_names_check_out_and_30_allowed(client, make_property):
    pid = make_property()
    start = date.today() + timedelta(days=10)
    fields = _err(get(client, pid, token("guest", TEST_GUEST), check_in=start.isoformat(),
                      check_out=(start + timedelta(days=31)).isoformat()))
    assert list(fields) == ["check_out"]
    r = get(client, pid, token("guest", TEST_GUEST), check_in=start.isoformat(),
            check_out=(start + timedelta(days=30)).isoformat())
    assert r.status_code == 200 and r.json()["data"]["price_estimate"]["nights"] == 30
