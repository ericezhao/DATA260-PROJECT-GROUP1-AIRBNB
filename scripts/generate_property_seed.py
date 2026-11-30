#!/usr/bin/env python3
"""Generate the property sample data (database/seed/properties.json).

    python3 scripts/generate_property_seed.py            # from the repository root

Deterministic: random.Random(1), so every run writes byte-identical JSON. The file is the
shared benchmark pool (pool_ref benchmark-pool-v1, API doc 12.5 and 19):

  * 240 properties, IDs 1-240, 40 in each of six cities (state CA)
  * host_id 501-506 only, 40 listings per host, spread over all cities
  * every property_type in every city; capacity/bedrooms/bathrooms realistic for the type
  * nightly_price 60.00-600.00 shaped by city, type and capacity; cleaning_fee 0.00-150.00
  * 3-9 amenities each (pet_friendly on about a third)
  * 230 active, 10 inactive; 24 unrated (rating null, review_count 0)
  * 1-3 photos each from the photo pool of the same type
  * about 60 host availability blocks between 2026-12-01 and 2027-03-31

Load it with scripts/load_property_seed.py.
"""
import json
import random
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "database" / "seed" / "properties.json"
POOL_REF = "benchmark-pool-v1"
SEED = 1

HOST_IDS = [501, 502, 503, 504, 505, 506]
PER_CITY = 40
POOL_SIZE = 8  # photos per property_type in media/pool/

# city: (postal codes, (lat_min, lat_max), (lng_min, lng_max), streets, price factor, area feels)
CITIES = {
    "San Jose": (
        ["95110", "95112", "95113", "95116", "95117", "95118", "95123", "95125", "95126", "95128"],
        (37.300, 37.360), (-121.940, -121.850),
        ["Almaden Ave", "Bird Ave", "Lincoln Ave", "Meridian Ave", "Park Ave", "Willow St", "Taylor St",
         "Hedding St", "Santa Clara St", "Race St", "Delmas Ave", "Minnesota Ave"],
        Decimal("0.95"),
        ["close to downtown", "in leafy Willow Glen", "near the Rose Garden", "a short ride from the arena",
         "on a quiet residential street", "near Japantown"],
    ),
    "Sunnyvale": (
        ["94085", "94086", "94087"],
        (37.355, 37.395), (-122.055, -122.000),
        ["Mathilda Ave", "Murphy Ave", "Evelyn Ave", "Washington Ave", "Fremont Ave", "Hollenbeck Ave",
         "Remington Dr", "Mary Ave", "Wolfe Rd", "Iowa Ave"],
        Decimal("1.05"),
        ["steps from historic Murphy Avenue", "near the Caltrain station", "beside Las Palmas Park",
         "in a calm family neighborhood", "close to tech campuses", "near the farmers market"],
    ),
    "Cupertino": (
        ["95014"],
        (37.308, 37.332), (-122.060, -122.015),
        ["Stevens Creek Blvd", "De Anza Blvd", "Homestead Rd", "Bubb Rd", "Rainbow Dr", "Blaney Ave",
         "Miller Ave", "Stelling Rd", "McClellan Rd", "Foothill Blvd"],
        Decimal("1.20"),
        ["at the foot of the hills", "near Memorial Park", "in a top-rated school district",
         "close to Main Street shops", "near Rancho San Antonio trails", "on a tree-lined street"],
    ),
    "Santa Clara": (
        ["95050", "95051", "95054"],
        (37.340, 37.385), (-121.990, -121.945),
        ["El Camino Real", "Benton St", "Homestead Rd", "Scott Blvd", "Lawrence Expy", "Monroe St",
         "Pomeroy Ave", "Kiely Blvd", "Lafayette St", "Bowers Ave"],
        Decimal("1.00"),
        ["near the university campus", "minutes from the convention center", "next to Central Park",
         "close to the stadium", "in a friendly suburban block", "near Mission City shops"],
    ),
    "Mountain View": (
        ["94040", "94041", "94043"],
        (37.378, 37.405), (-122.105, -122.065),
        ["Castro St", "Dana St", "California St", "Shoreline Blvd", "Rengstorff Ave", "Grant Rd",
         "Calderon Ave", "Mercy St", "Escuela Ave", "Villa St"],
        Decimal("1.20"),
        ["a block from Castro Street", "near Shoreline Park", "next to the light rail",
         "close to Cuesta Park", "in the Old Mountain View area", "near the transit center"],
    ),
    "Palo Alto": (
        ["94301", "94303", "94306"],
        (37.418, 37.448), (-122.155, -122.115),
        ["University Ave", "Hamilton Ave", "Middlefield Rd", "Embarcadero Rd", "Waverley St", "Bryant St",
         "Lincoln Ave", "Channing Ave", "Cowper St", "Alma St"],
        Decimal("1.35"),
        ["near University Avenue", "close to the university", "in historic Professorville",
         "near the Baylands preserve", "beside Rinconada Park", "a short walk from downtown"],
    ),
}

# property_type per city (sums to 40, every type present)
TYPE_MIX = {"apartment": 10, "house": 8, "condo": 7, "cabin": 4, "private_room": 7, "shared_room": 4}

TYPE_LABEL = {"apartment": "apartment", "house": "house", "condo": "condo", "cabin": "cabin",
              "private_room": "private room", "shared_room": "shared room"}
BASE_PRICE = {"shared_room": 55, "private_room": 80, "apartment": 130, "condo": 145, "cabin": 160, "house": 190}
PER_GUEST = {"shared_room": 5, "private_room": 10, "apartment": 15, "condo": 17, "cabin": 18, "house": 20}

AMENITY_WEIGHTS = {  # relative chance per type (pet_friendly handled separately)
    "wifi": 10, "kitchen": 7, "parking": 6, "washer": 5, "air_conditioning": 5, "heating": 7,
    "pool": 2, "workspace": 5, "tv": 6, "hot_tub": 2, "ev_charger": 3,
}
TYPE_AMENITY_BOOST = {
    "house": {"pool": 3, "parking": 3, "washer": 2, "hot_tub": 2},
    "cabin": {"hot_tub": 5, "heating": 3, "parking": 2},
    "condo": {"pool": 2, "air_conditioning": 2, "ev_charger": 2},
    "apartment": {"workspace": 2, "air_conditioning": 1},
    "private_room": {"workspace": 2, "wifi": 3},
    "shared_room": {"wifi": 4, "kitchen": 1},
}
AMENITY_PHRASE = {
    "wifi": "fast wifi", "kitchen": "a full kitchen", "parking": "free parking", "washer": "an in-unit washer",
    "air_conditioning": "air conditioning", "heating": "central heating", "pool": "a pool",
    "pet_friendly": "room for pets", "workspace": "a dedicated workspace", "tv": "a smart TV",
    "hot_tub": "a private hot tub", "ev_charger": "an EV charger",
}
ADJECTIVES = ["Bright", "Cozy", "Modern", "Quiet", "Sunny", "Spacious", "Charming", "Airy", "Stylish", "Comfortable"]
FEEL_SHORT = {
    "San Jose": ["Downtown San Jose", "Willow Glen", "Japantown", "Rose Garden"],
    "Sunnyvale": ["Murphy Avenue", "Las Palmas", "Downtown Sunnyvale", "Ortega Park"],
    "Cupertino": ["the Cupertino hills", "Memorial Park", "Main Street", "Rancho Rinconada"],
    "Santa Clara": ["the university", "Central Park", "Old Quad", "Mission City"],
    "Mountain View": ["Castro Street", "Shoreline", "Cuesta Park", "Old Mountain View"],
    "Palo Alto": ["University Avenue", "Professorville", "Midtown Palo Alto", "Rinconada Park"],
}

BLOCK_WINDOW = (date(2026, 12, 1), date(2027, 3, 31))
BLOCK_COUNT = 60
CREATED_FROM = datetime(2025, 1, 6, 9, 0, 0)


def _money(v) -> str:
    return str(Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _sizes(rng: random.Random, ptype: str) -> tuple[int, int, str]:
    """(capacity, bedrooms, bathrooms) realistic for the type."""
    if ptype == "shared_room":
        return rng.randint(1, 2), 1, "1.0"
    if ptype == "private_room":
        return rng.randint(1, 2), 1, rng.choice(["1.0", "1.0", "1.5"])
    if ptype == "apartment":
        bedrooms = rng.choice([0, 1, 1, 2, 2, 3])
        capacity = min(8, max(2, bedrooms * 2 + rng.randint(0, 2)))
        bathrooms = {0: "1.0", 1: "1.0", 2: rng.choice(["1.0", "1.5", "2.0"]), 3: rng.choice(["2.0", "2.5"])}[bedrooms]
        return capacity, bedrooms, bathrooms
    if ptype == "condo":
        bedrooms = rng.choice([1, 2, 2, 3])
        capacity = min(8, bedrooms * 2 + rng.randint(0, 1))
        bathrooms = {1: "1.0", 2: rng.choice(["1.5", "2.0"]), 3: rng.choice(["2.0", "2.5"])}[bedrooms]
        return capacity, bedrooms, bathrooms
    if ptype == "cabin":
        bedrooms = rng.choice([1, 2, 2, 3])
        capacity = min(8, bedrooms * 2 + rng.randint(0, 2))
        bathrooms = {1: "1.0", 2: rng.choice(["1.0", "1.5"]), 3: "2.0"}[bedrooms]
        return capacity, bedrooms, bathrooms
    bedrooms = rng.choice([2, 3, 3, 4, 4, 5])           # house
    capacity = min(12, max(4, bedrooms * 2 + rng.randint(0, 2)))
    bathrooms = {2: "1.5", 3: rng.choice(["2.0", "2.5"]), 4: rng.choice(["2.5", "3.0"]), 5: rng.choice(["3.0", "3.5", "4.0"])}[bedrooms]
    return capacity, bedrooms, bathrooms


def _price(rng: random.Random, city: str, ptype: str, capacity: int) -> str:
    raw = (Decimal(BASE_PRICE[ptype]) + Decimal(PER_GUEST[ptype] * capacity)) * CITIES[city][4]
    raw *= Decimal(str(round(rng.uniform(0.85, 1.20), 3)))
    value = int(raw.to_integral_value(rounding=ROUND_HALF_UP))
    return _money(min(600, max(60, value)))


def _cleaning_fee(rng: random.Random, ptype: str, capacity: int) -> str:
    if ptype in ("shared_room", "private_room"):
        fee = rng.choice([0, 0, 10, 15, 20, 25])
    else:
        fee = min(150, 30 + capacity * rng.choice([5, 8, 10]) + rng.choice([0, 5, 10, 15]))
    return _money(fee)


def _amenities(rng: random.Random, ptype: str) -> list[str]:
    count = rng.randint(3, 9)
    chosen = ["pet_friendly"] if rng.random() < 0.36 else []
    pool = dict(AMENITY_WEIGHTS)
    for k, v in TYPE_AMENITY_BOOST.get(ptype, {}).items():
        pool[k] += v
    while len(chosen) < count:
        names = [n for n in pool if n not in chosen]
        chosen.append(rng.choices(names, weights=[pool[n] for n in names], k=1)[0])
    return sorted(chosen)


def _title(rng: random.Random, city: str, ptype: str, bedrooms: int) -> str:
    adj = rng.choice(ADJECTIVES)
    place = rng.choice(FEEL_SHORT[city])
    if ptype in ("apartment", "condo", "house", "cabin"):
        size = "Studio" if bedrooms == 0 else f"{bedrooms}BR"
        label = "" if bedrooms == 0 and ptype == "apartment" else " " + TYPE_LABEL[ptype].title()
        name = f"{adj} {size}{label}"
    else:
        name = f"{adj} {TYPE_LABEL[ptype].title()}"
    return f"{name} near {place}"


def _description(rng: random.Random, city: str, ptype: str, capacity: int, bedrooms: int,
                 amenities: list[str]) -> str:
    feel = rng.choice(CITIES[city][5])
    highlights = rng.sample(amenities, k=min(len(amenities), rng.choice([2, 3])))
    phrases = [AMENITY_PHRASE[a] for a in highlights]
    listing = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + " and " + phrases[-1]
    if ptype == "shared_room":
        intro = f"A budget-friendly bed in a shared room {feel} in {city}."
        stay = "Ideal for solo travelers and students who mostly need a clean place to sleep."
    elif ptype == "private_room":
        intro = f"A private room in a lived-in home {feel} in {city}."
        stay = f"Sleeps {capacity} with a lock on the door and shared common areas."
    else:
        rooms = "a studio layout" if bedrooms == 0 else f"{bedrooms} bedroom{'s' if bedrooms > 1 else ''}"
        intro = f"A {rng.choice(['well-kept', 'freshly updated', 'welcoming', 'thoughtfully furnished'])} " \
                f"{TYPE_LABEL[ptype]} {feel} in {city} with {rooms}."
        stay = f"Sleeps up to {capacity} guests, good for {rng.choice(['families', 'small groups', 'work trips', 'longer stays'])}."
    return f"{intro} Guests enjoy {listing}. {stay}"


def generate() -> dict:
    rng = random.Random(SEED)
    properties: list[dict] = []
    for c_index, city in enumerate(CITIES):
        postal_codes, lat_rng, lng_rng, streets, _factor, _feels = CITIES[city]
        types = [t for t, n in TYPE_MIX.items() for _ in range(n)]
        rng.shuffle(types)
        for i, ptype in enumerate(types):
            pid = c_index * PER_CITY + i + 1
            host_id = HOST_IDS[(pid - 1) % len(HOST_IDS)]
            capacity, bedrooms, bathrooms = _sizes(rng, ptype)
            amenities = _amenities(rng, ptype)
            n_photos = rng.randint(1, 3)
            pool_numbers = rng.sample(range(1, POOL_SIZE + 1), n_photos)
            created = CREATED_FROM + timedelta(days=rng.randint(0, 600), minutes=rng.randint(0, 600))
            properties.append({
                "property_id": pid,
                "host_id": host_id,
                "title": _title(rng, city, ptype, bedrooms),
                "description": _description(rng, city, ptype, capacity, bedrooms, amenities),
                "property_type": ptype,
                "address": {
                    "line1": f"{rng.randint(10, 3999)} {rng.choice(streets)}",
                    "city": city, "state": "CA", "postal_code": rng.choice(postal_codes), "country": "USA",
                },
                "location": {"lat": round(rng.uniform(*lat_rng), 6), "lng": round(rng.uniform(*lng_rng), 6)},
                "capacity": capacity,
                "bedrooms": bedrooms,
                "bathrooms": bathrooms,
                "amenities": amenities,
                "nightly_price": _price(rng, city, ptype, capacity),
                "cleaning_fee": _cleaning_fee(rng, ptype, capacity),
                "currency": "USD",
                "status": "active",
                "rating": None,
                "review_count": 0,
                "created_datetime": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "photos": [
                    {"position": pos, "file_key": f"{ptype}_{n:02d}.jpg",
                     "url": f"/media/properties/{pid}/{pos}.jpg"}
                    for pos, n in enumerate(pool_numbers, start=1)
                ],
            })

    ids = [p["property_id"] for p in properties]
    # 10 inactive listings; property 1 stays active (used in the README examples)
    for pid in rng.sample(ids[1:], 10):
        properties[pid - 1]["status"] = "inactive"
    unrated = set(rng.sample(ids, 24))
    for p in properties:
        if p["property_id"] not in unrated:
            p["rating"] = _money(rng.uniform(3.5, 5.0))
            p["review_count"] = rng.randint(1, 250)

    blocks = []
    window_days = (BLOCK_WINDOW[1] - BLOCK_WINDOW[0]).days
    for n, pid in enumerate(sorted(rng.sample(ids, BLOCK_COUNT)), start=1):
        nights = rng.randint(2, 7)
        start = BLOCK_WINDOW[0] + timedelta(days=rng.randint(0, window_days - nights))
        blocks.append({
            "availability_id": n, "property_id": pid,
            "start_date": start.isoformat(), "end_date": (start + timedelta(days=nights)).isoformat(),
            "status": "blocked", "source": "host",
            "note": rng.choice(["Owner stay", "Maintenance", "Deep cleaning", "Family visit", "Repairs"]),
        })

    return {
        "pool_ref": POOL_REF,
        "seed": SEED,
        "generator": "scripts/generate_property_seed.py",
        "counts": {"properties": len(properties), "availability_blocks": len(blocks)},
        "properties": properties,
        "availability_blocks": blocks,
    }


def render(data: dict) -> str:
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


def main() -> None:
    data = generate()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(data), encoding="utf-8")
    print(f"Wrote {OUT.relative_to(ROOT)}: {data['counts']['properties']} properties, "
          f"{data['counts']['availability_blocks']} availability blocks (seed {SEED}, {POOL_REF}).")


if __name__ == "__main__":
    main()
