"""POST /api/v1/properties/search (API doc 7.2 + agreed q keyword)."""
import re
from datetime import date, timedelta

import pytest

from app.cache.invalidation import invalidate_availability, invalidate_listing
from app.cache.redis_cache import PropertyCache

from .conftest import TEST_GUEST, token

URL = "/api/v1/properties/search"
BASE = date.today() + timedelta(days=40)
D = lambda n: (BASE + timedelta(days=n)).isoformat()  # noqa: E731
ITEM_FIELDS = ["property_id", "title", "property_type", "city", "capacity", "bedrooms", "nightly_price", "currency",
               "rating", "review_count", "amenities", "thumbnail_url"]


@pytest.fixture
def world(make_property):
    """Six listings in one private test city."""
    m = make_property
    ids = {
        "a": m(title="Bright zebrawood apartment", description="Calm place.", property_type="apartment", capacity=2,
               nightly_price="100.00", cleaning_fee="20.00", rating="4.80", review_count=10,
               amenities=["wifi", "kitchen", "parking"], photos=["apartment_01.jpg", "apartment_02.jpg"]),
        "b": m(title="Family house with yard", description="Near a quiet zebrawood park.", property_type="house",
               capacity=8, nightly_price="300.00", cleaning_fee="80.00", rating="4.80", review_count=50,
               amenities=["wifi", "pool", "parking", "pet_friendly"], photos=["house_01.jpg"]),
        "c": m(title="Simple condo downtown", description="Practical.", property_type="condo", capacity=4,
               nightly_price="150.00", cleaning_fee="0.00", rating="3.90", review_count=5,
               amenities=["kitchen", "parking"], photos=[]),
        "d": m(title="Unrated cabin retreat", description="New listing.", property_type="cabin", capacity=4,
               nightly_price="200.00", rating=None, review_count=0, amenities=["heating", "kitchen", "parking"]),
        "inactive": m(title="Inactive apartment", property_type="apartment", status="inactive"),
        "draft": m(title="Draft apartment", property_type="apartment", status="draft"),
    }
    return m.city, ids


def search(client, city, who=None, **body):
    return client.post(URL, json={"location": city, "search_strategy": "indexed", **body},
                       headers=who or token("guest", TEST_GUEST))


def ids_of(r):
    assert r.status_code == 200, r.text
    return [i["property_id"] for i in r.json()["data"]["items"]]


# ---------- shape ----------

def test_response_shape_matches_doc(client, world):
    city, ids = world
    r = search(client, city, page_size=20)
    d = r.json()["data"]
    assert list(d) == ["items", "page", "page_size", "total", "total_pages", "search_meta"]
    assert (d["page"], d["page_size"], d["total"], d["total_pages"]) == (1, 20, 4, 1)
    item = next(i for i in d["items"] if i["property_id"] == ids["a"])
    assert list(item) == ITEM_FIELDS
    assert item == {"property_id": ids["a"], "title": "Bright zebrawood apartment", "property_type": "apartment",
                    "city": city, "capacity": 2, "bedrooms": 2, "nightly_price": "100.00", "currency": "USD",
                    "rating": "4.80", "review_count": 10, "amenities": ["kitchen", "parking", "wifi"],
                    "thumbnail_url": f"/media/properties/{ids['a']}/1.jpg"}
    no_photo = next(i for i in d["items"] if i["property_id"] == ids["c"])
    assert no_photo["thumbnail_url"] is None
    assert set(d["search_meta"]) == {"strategy", "cache", "query_ms"} and d["search_meta"]["strategy"] == "indexed"


def test_only_active_listings(client, world):
    city, ids = world
    got = ids_of(search(client, city))
    assert ids["inactive"] not in got and ids["draft"] not in got and len(got) == 4


def test_total_before_fees_with_dates(client, world):
    city, ids = world
    items = search(client, city, check_in=D(0), check_out=D(3)).json()["data"]["items"]
    by_id = {i["property_id"]: i for i in items}
    assert by_id[ids["a"]]["total_before_fees"] == "320.00"   # 3 x 100 + 20
    assert by_id[ids["c"]]["total_before_fees"] == "450.00"   # 3 x 150 + 0
    assert "total_before_fees" not in search(client, city).json()["data"]["items"][0]


# ---------- filters ----------

def test_location_case_insensitive_and_exact(client, world):
    city, ids = world
    assert len(ids_of(search(client, city.upper()))) == 4
    assert ids_of(search(client, "  " + city.lower() + " ")) and ids_of(search(client, city[:-1])) == []


def test_guests_capacity(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, guests=5))) == {ids["b"]}
    assert set(ids_of(search(client, city, guests=4))) == {ids["b"], ids["c"], ids["d"]}


def test_price_range_inclusive(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, price_min="150.00", price_max="200.00"))) == {ids["c"], ids["d"]}
    assert set(ids_of(search(client, city, price_min="250.00"))) == {ids["b"]}
    assert set(ids_of(search(client, city, price_max="100.00"))) == {ids["a"]}


def test_property_types(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, property_types=["apartment", "cabin"]))) == {ids["a"], ids["d"]}


def test_every_requested_amenity_present(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, amenities=["parking", "kitchen"]))) == {ids["a"], ids["c"], ids["d"]}
    assert set(ids_of(search(client, city, amenities=["wifi", "pool"]))) == {ids["b"]}
    assert ids_of(search(client, city, amenities=["hot_tub"])) == []


def test_min_rating_excludes_unrated(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, min_rating=4.5))) == {ids["a"], ids["b"]}
    assert ids["d"] not in ids_of(search(client, city, min_rating=0))


@pytest.mark.parametrize("status", ["blocked", "held", "booked"])
def test_dates_exclude_overlapping_blocks(client, make_property, status):
    pid = make_property(blocks=[{"start_date": BASE + timedelta(days=5), "end_date": BASE + timedelta(days=8),
                                 "status": status, "source": "host" if status == "blocked" else "booking"}])
    other = make_property()
    city = make_property.city
    assert ids_of(search(client, city, check_in=D(6), check_out=D(7))) == [other]
    assert ids_of(search(client, city, check_in=D(4), check_out=D(6))) == [other]       # overlaps the start
    assert set(ids_of(search(client, city, check_in=D(2), check_out=D(5)))) == {pid, other}  # ends on start (exclusive)
    assert set(ids_of(search(client, city, check_in=D(8), check_out=D(9)))) == {pid, other}  # starts on end


def test_q_like_for_indexed_and_cached(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, q="zebrawood"))) == {ids["a"], ids["b"]}   # title + description
    assert set(ids_of(search(client, city, q="ZEBRAWOOD", search_strategy="cached"))) == {ids["a"], ids["b"]}
    assert set(ids_of(search(client, city, q="downtown"))) == {ids["c"]}
    assert ids_of(search(client, city, q="%")) == []          # wildcards are escaped
    assert ids_of(search(client, city, q="_")) == []


def test_q_fulltext_match(client, world):
    city, ids = world
    assert set(ids_of(search(client, city, q="zebrawood", search_strategy="fulltext"))) == {ids["a"], ids["b"]}
    assert set(ids_of(search(client, city, q="yard condo", search_strategy="fulltext"))) == {ids["b"], ids["c"]}
    assert ids_of(search(client, city, q="nonexistentword", search_strategy="fulltext")) == []


def test_all_strategies_same_results_without_q(client, world):
    city, _ = world
    body = {"guests": 2, "amenities": ["parking"], "sort": "price_asc"}
    results = [ids_of(search(client, city, search_strategy=s, **body)) for s in ("indexed", "fulltext", "cached")]
    assert results[0] == results[1] == results[2] and len(results[0]) == 4


# ---------- sorting and pagination ----------

def test_sorts(client, world):
    city, ids = world
    assert ids_of(search(client, city, sort="relevance")) == [ids["b"], ids["a"], ids["c"], ids["d"]]
    assert ids_of(search(client, city)) == [ids["b"], ids["a"], ids["c"], ids["d"]]  # default relevance
    assert ids_of(search(client, city, sort="rating")) == [ids["b"], ids["a"], ids["c"], ids["d"]]
    assert ids_of(search(client, city, sort="price_asc")) == [ids["a"], ids["c"], ids["d"], ids["b"]]
    assert ids_of(search(client, city, sort="price_desc")) == [ids["b"], ids["d"], ids["c"], ids["a"]]


def test_pagination(client, world):
    city, ids = world
    p1 = search(client, city, sort="price_asc", page=1, page_size=3).json()["data"]
    p2 = search(client, city, sort="price_asc", page=2, page_size=3).json()["data"]
    p3 = search(client, city, sort="price_asc", page=3, page_size=3).json()["data"]
    assert [i["property_id"] for i in p1["items"]] == [ids["a"], ids["c"], ids["d"]]
    assert [i["property_id"] for i in p2["items"]] == [ids["b"]]
    assert p3["items"] == [] and (p1["total"], p1["total_pages"]) == (4, 2)
    empty = search(client, city, amenities=["ev_charger"]).json()["data"]
    assert (empty["total"], empty["total_pages"]) == (0, 0)


# ---------- cache ----------

def cached(client, city, **body):
    return client.post(URL, json={"location": city, **body}, headers=token("guest", TEST_GUEST))


def test_cached_is_default_miss_then_hit_key_and_ttl(client, world, redis_fake):
    city, _ = world
    r1, r2 = cached(client, city), cached(client, city)
    assert (r1.headers["X-Cache"], r2.headers["X-Cache"]) == ("MISS", "HIT")
    assert r1.json()["data"]["search_meta"]["strategy"] == "cached"
    assert (r1.json()["data"]["search_meta"]["cache"], r2.json()["data"]["search_meta"]["cache"]) == ("MISS", "HIT")
    [key] = [k for k in redis_fake.store if k.startswith("search:")]
    assert re.fullmatch(r"search:1:[0-9a-f]{64}", key) and redis_fake.ttl[key] == 300
    d1, d2 = r1.json()["data"], r2.json()["data"]
    d1.pop("search_meta"), d2.pop("search_meta")
    assert d1 == d2


def test_normalized_filters_share_a_key(client, world):
    city, _ = world
    cached(client, city, amenities=["parking", "kitchen"], property_types=["condo", "apartment"], price_min="50")
    r = cached(client, city.upper(), amenities=["kitchen", "parking"], property_types=["apartment", "condo"],
               price_min="50.00")
    assert r.headers["X-Cache"] == "HIT"
    assert cached(client, city, page=2).headers["X-Cache"] == "MISS"   # page is part of the key


def test_epoch_increment_invalidates(client, world, redis_fake):
    city, ids = world
    cached(client, city)
    invalidate_listing(PropertyCache(redis_fake), ids["a"])
    r = cached(client, city)
    assert r.headers["X-Cache"] == "MISS"
    assert any(k.startswith("search:1:") for k in redis_fake.store)
    invalidate_availability(PropertyCache(redis_fake), ids["a"])
    assert cached(client, city).headers["X-Cache"] == "MISS"


def test_no_stale_price_after_db_change_and_invalidation(client, world, redis_fake, engine):
    from sqlalchemy import text
    city, ids = world
    first = cached(client, city, sort="price_asc").json()["data"]["items"][0]
    assert first["nightly_price"] == "100.00"
    with engine.begin() as c:
        c.execute(text("UPDATE properties SET nightly_price = 95.00 WHERE property_id = :p"), {"p": ids["a"]})
    invalidate_listing(PropertyCache(redis_fake), ids["a"])
    r = cached(client, city, sort="price_asc")
    assert r.headers["X-Cache"] == "MISS" and r.json()["data"]["items"][0]["nightly_price"] == "95.00"


def test_redis_down_bypass_200(client, world, redis_fake):
    city, _ = world
    redis_fake.down = True
    r = cached(client, city)
    assert r.status_code == 200 and r.headers["X-Cache"] == "BYPASS"
    assert r.json()["data"]["search_meta"] == {**r.json()["data"]["search_meta"], "strategy": "cached",
                                               "cache": "BYPASS"}
    assert r.json()["data"]["total"] == 4


def test_indexed_and_fulltext_do_not_touch_redis(client, world, redis_fake):
    city, _ = world
    redis_fake.calls.clear()                    # ignore the startup flush
    for s in ("indexed", "fulltext"):
        r = search(client, city, search_strategy=s)
        assert r.headers["X-Cache"] == "BYPASS"
    # only the per-user rate-limit counter (INCR/EXPIRE); no cache reads or writes
    assert set(redis_fake.calls) <= {"incr", "expire"}
    assert not any(k.startswith(("search:", "property:")) for k in redis_fake.store)


# ---------- errors ----------

@pytest.mark.parametrize("body,field", [
    ({"unknown": 1}, "unknown"),
    ({"guests": 0}, "guests"),
    ({"guests": 17}, "guests"),
    ({"price_min": "abc"}, "price_min"),
    ({"price_min": "-1.00"}, "price_min"),
    ({"price_min": "10.005"}, "price_min"),
    ({"price_min": "300.00", "price_max": "100.00"}, "price_max"),
    ({"property_types": ["villa"]}, "property_types.0"),
    ({"amenities": ["wifi", "wifi"]}, "amenities"),
    ({"amenities": ["sauna"]}, "amenities.0"),
    ({"min_rating": 6}, "min_rating"),
    ({"sort": "newest"}, "sort"),
    ({"search_strategy": "mongo"}, "search_strategy"),
    ({"page": 0}, "page"),
    ({"page_size": 101}, "page_size"),
    ({"q": ""}, "q"),
    ({"q": "x" * 101}, "q"),
    ({"check_in": D(0)}, "check_out"),
    ({"check_out": D(1)}, "check_in"),
    ({"check_in": D(2), "check_out": D(2)}, "check_out"),
    ({"check_in": (date.today() - timedelta(days=1)).isoformat(), "check_out": D(1)}, "check_in"),
])
def test_invalid_filters_422(client, body, field):
    r = client.post(URL, json=body, headers=token("guest", TEST_GUEST))
    assert r.status_code == 422, (body, r.text)
    assert r.json()["error"]["code"] == "INVALID_FILTER"
    assert field in r.json()["error"]["fields"], r.json()["error"]["fields"]


def test_date_range_over_365_days_400(client):
    r = client.post(URL, json={"check_in": D(0), "check_out": D(366)}, headers=token("guest", TEST_GUEST))
    assert r.status_code == 400 and r.json()["error"]["code"] == "DATE_RANGE_TOO_LONG"
    ok = client.post(URL, json={"location": "Nowhere", "check_in": D(0), "check_out": D(365)},
                     headers=token("guest", TEST_GUEST))
    assert ok.status_code == 200


def test_requires_token_any_role_allowed(client, world):
    city, _ = world
    assert client.post(URL, json={"location": city}).status_code == 401
    for role, uid in (("guest", 1), ("host", 501), ("admin", 1)):
        assert client.post(URL, json={"location": city}, headers=token(role, uid)).status_code == 200
