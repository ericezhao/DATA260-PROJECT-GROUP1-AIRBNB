"""Seed generator determinism and distribution (database/seed/properties.json)."""
import collections
import importlib.util
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.config import SERVICE_DIR

ROOT = Path(__file__).resolve().parents[3]
SEED_FILE = ROOT / "database" / "seed" / "properties.json"
POOL = SERVICE_DIR / "media" / "pool"
CITIES = {"San Jose", "Sunnyvale", "Cupertino", "Santa Clara", "Mountain View", "Palo Alto"}
TYPES = {"apartment", "house", "condo", "cabin", "private_room", "shared_room"}
AMENITIES = {"wifi", "kitchen", "parking", "washer", "air_conditioning", "heating", "pool", "pet_friendly",
             "workspace", "tv", "hot_tub", "ev_charger"}


def _generator():
    spec = importlib.util.spec_from_file_location("generate_property_seed", ROOT / "scripts" / "generate_property_seed.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def data():
    return json.loads(SEED_FILE.read_text(encoding="utf-8"))


def test_generator_is_deterministic_and_matches_committed_file():
    gen = _generator()
    first, second = gen.render(gen.generate()), gen.render(gen.generate())
    assert first == second
    assert first == SEED_FILE.read_text(encoding="utf-8")


def test_counts_ids_cities_status(data):
    props = data["properties"]
    assert data["pool_ref"] == "benchmark-pool-v1"
    assert [p["property_id"] for p in props] == list(range(1, 241))
    assert collections.Counter(p["address"]["city"] for p in props) == {c: 40 for c in CITIES}
    assert collections.Counter(p["status"] for p in props) == {"active": 230, "inactive": 10}
    assert all(p["address"]["state"] == "CA" and p["address"]["country"] == "USA" for p in props)


def test_every_type_in_every_city(data):
    for city in CITIES:
        assert {p["property_type"] for p in data["properties"] if p["address"]["city"] == city} == TYPES


def test_hosts_only_501_to_506_spread_across_cities(data):
    props = data["properties"]
    assert collections.Counter(p["host_id"] for p in props) == {h: 40 for h in range(501, 507)}
    for h in range(501, 507):
        assert {p["address"]["city"] for p in props if p["host_id"] == h} == CITIES


def test_sizes_realistic_and_in_range(data):
    for p in data["properties"]:
        assert 1 <= p["capacity"] <= 16 and 0 <= p["bedrooms"] <= 20
        bath = Decimal(p["bathrooms"])
        assert 0 <= bath <= 20 and (bath * 2) % 1 == 0
        if p["property_type"] == "shared_room":
            assert 1 <= p["capacity"] <= 2
        if p["property_type"] == "house":
            assert 4 <= p["capacity"] <= 12


def test_prices_fees_and_ratings(data):
    unrated = 0
    for p in data["properties"]:
        assert Decimal("60.00") <= Decimal(p["nightly_price"]) <= Decimal("600.00")
        assert Decimal("0.00") <= Decimal(p["cleaning_fee"]) <= Decimal("150.00")
        assert p["nightly_price"].count(".") == 1 and len(p["nightly_price"].split(".")[1]) == 2
        if p["rating"] is None:
            unrated += 1
            assert p["review_count"] == 0
        else:
            assert Decimal("3.50") <= Decimal(p["rating"]) <= Decimal("5.00")
            assert 1 <= p["review_count"] <= 250
    assert unrated == 24


def test_amenity_rules(data):
    props = data["properties"]
    for p in props:
        assert 3 <= len(p["amenities"]) <= 9
        assert len(set(p["amenities"])) == len(p["amenities"]) and set(p["amenities"]) <= AMENITIES
    pet = sum("pet_friendly" in p["amenities"] for p in props) / len(props)
    assert 0.28 <= pet <= 0.40
    assert len({tuple(p["amenities"]) for p in props}) > 150  # varied


def test_titles_descriptions(data):
    for p in data["properties"]:
        assert 5 <= len(p["title"]) <= 120 and len(p["description"]) <= 5000
    assert len({p["title"] for p in data["properties"]}) > 150


def test_photos_reference_same_type_pool(data):
    for p in data["properties"]:
        assert 1 <= len(p["photos"]) <= 3
        assert [ph["position"] for ph in p["photos"]] == list(range(1, len(p["photos"]) + 1))
        for ph in p["photos"]:
            assert ph["url"] == f"/media/properties/{p['property_id']}/{ph['position']}.jpg"
            assert ph["file_key"].startswith(p["property_type"] + "_")


def test_every_photo_file_exists_in_pool(data):
    keys = {ph["file_key"] for p in data["properties"] for ph in p["photos"]}
    missing = sorted(k for k in keys if not (POOL / k).is_file())
    assert not missing, f"{len(missing)} pool files missing, e.g. {missing[:5]}"


def test_host_blocks(data):
    blocks = data["availability_blocks"]
    assert 55 <= len(blocks) <= 65
    for b in blocks:
        start, end = date.fromisoformat(b["start_date"]), date.fromisoformat(b["end_date"])
        assert end > start and 2 <= (end - start).days <= 7
        assert date(2026, 12, 1) <= start and end <= date(2027, 3, 31)
        assert (b["status"], b["source"]) == ("blocked", "host")
