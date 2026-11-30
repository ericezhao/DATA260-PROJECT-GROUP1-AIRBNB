#!/usr/bin/env python3
"""Create the property-service tables and load database/seed/properties.json into MySQL.

    PYTHONPATH=. .venv/bin/python scripts/load_property_seed.py      # from the repository root

1. Executes database/mysql/03_properties.sql statement by statement (CREATE TABLE IF NOT EXISTS).
2. Upserts every seed row with INSERT ... ON DUPLICATE KEY UPDATE, in one transaction.
   Seed rows get fixed IDs and timestamps, and amenities/photos/host blocks of the seed
   properties that are not in the file are removed, so running it twice gives identical data.
   Listings with IDs above the seed range, saved properties and booking-sourced blocks are untouched.
3. Invalidates the property-service Redis cache (property:{id} and availability:{id}:* for the seed
   listings, search_epoch + 1), best effort: if Redis is down the keys expire by their TTL.
4. Prints the row count of every property-service table.

Connection settings come from the repository-root .env (shared.config.InfraSettings).
Regenerate the JSON first with scripts/generate_property_seed.py if you changed the generator.
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import bindparam, create_engine, text

from shared.config import InfraSettings

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "mysql" / "03_properties.sql"
SEED = ROOT / "database" / "seed" / "properties.json"
TABLES = ["properties", "property_amenities", "property_photos", "availability_blocks",
          "saved_properties", "property_processed_events", "property_reservation_states"]
BLOCK_UPDATED = "2026-11-01 17:00:00"


def sql_statements(path: Path) -> list[str]:
    """Split a schema script into statements (drops -- comments; no ';' inside literals here)."""
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith("--")]
    body = "\n".join(re.sub(r"\s--\s.*$", "", ln) for ln in lines)
    return [s.strip() for s in body.split(";") if s.strip()]


def _dt(iso_z: str) -> str:
    return datetime.strptime(iso_z, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%d %H:%M:%S")


UPSERT_PROPERTY = text("""
INSERT INTO properties (property_id, host_id, title, description, property_type, address_line1, city, state,
    postal_code, country, latitude, longitude, capacity, bedrooms, bathrooms, nightly_price, cleaning_fee,
    currency, status, rating, review_count, version, availability_version, created_datetime, updated_datetime)
VALUES (:property_id, :host_id, :title, :description, :property_type, :line1, :city, :state, :postal_code,
    :country, :lat, :lng, :capacity, :bedrooms, :bathrooms, :nightly_price, :cleaning_fee, :currency, :status,
    :rating, :review_count, 1, 1, :created, :created)
ON DUPLICATE KEY UPDATE host_id = VALUES(host_id), title = VALUES(title), description = VALUES(description),
    property_type = VALUES(property_type), address_line1 = VALUES(address_line1), city = VALUES(city),
    state = VALUES(state), postal_code = VALUES(postal_code), country = VALUES(country),
    latitude = VALUES(latitude), longitude = VALUES(longitude), capacity = VALUES(capacity),
    bedrooms = VALUES(bedrooms), bathrooms = VALUES(bathrooms), nightly_price = VALUES(nightly_price),
    cleaning_fee = VALUES(cleaning_fee), currency = VALUES(currency), status = VALUES(status),
    rating = VALUES(rating), review_count = VALUES(review_count), version = 1, availability_version = 1,
    created_datetime = VALUES(created_datetime), updated_datetime = VALUES(updated_datetime)
""")
UPSERT_AMENITY = text("INSERT INTO property_amenities (property_id, amenity) VALUES (:property_id, :amenity) "
                      "ON DUPLICATE KEY UPDATE amenity = VALUES(amenity)")
UPSERT_PHOTO = text("INSERT INTO property_photos (photo_id, property_id, position, file_key, url) "
                    "VALUES (:photo_id, :property_id, :position, :file_key, :url) "
                    "ON DUPLICATE KEY UPDATE property_id = VALUES(property_id), position = VALUES(position), "
                    "file_key = VALUES(file_key), url = VALUES(url)")
UPSERT_BLOCK = text("""
INSERT INTO availability_blocks (availability_id, property_id, start_date, end_date, status, source,
    reservation_id, guest_id, note, updated_datetime)
VALUES (:availability_id, :property_id, :start_date, :end_date, :status, :source, NULL, NULL, :note, :updated)
ON DUPLICATE KEY UPDATE property_id = VALUES(property_id), start_date = VALUES(start_date),
    end_date = VALUES(end_date), status = VALUES(status), source = VALUES(source), reservation_id = NULL,
    guest_id = NULL, note = VALUES(note), updated_datetime = VALUES(updated_datetime)
""")


def load(engine, data: dict) -> None:
    props = data["properties"]
    ids = [p["property_id"] for p in props]
    photo_rows, photo_id = [], 0
    for p in props:
        for ph in p["photos"]:
            photo_id += 1
            photo_rows.append({"photo_id": photo_id, "property_id": p["property_id"], **ph})
    block_ids = [b["availability_id"] for b in data["availability_blocks"]]
    with engine.begin() as conn:
        # Remove photos whose (property_id, position) would collide with a different photo_id.
        conn.execute(text("DELETE FROM property_photos WHERE property_id IN :ids AND photo_id NOT IN :keep")
                     .bindparams(bindparam("ids", expanding=True), bindparam("keep", expanding=True)),
                     {"ids": ids, "keep": [r["photo_id"] for r in photo_rows]})
        conn.execute(UPSERT_PROPERTY, [{
            "property_id": p["property_id"], "host_id": p["host_id"], "title": p["title"],
            "description": p["description"], "property_type": p["property_type"],
            "line1": p["address"]["line1"], "city": p["address"]["city"], "state": p["address"]["state"],
            "postal_code": p["address"]["postal_code"], "country": p["address"]["country"],
            "lat": p["location"]["lat"], "lng": p["location"]["lng"], "capacity": p["capacity"],
            "bedrooms": p["bedrooms"], "bathrooms": p["bathrooms"], "nightly_price": p["nightly_price"],
            "cleaning_fee": p["cleaning_fee"], "currency": p["currency"], "status": p["status"],
            "rating": p["rating"], "review_count": p["review_count"], "created": _dt(p["created_datetime"]),
        } for p in props])
        for p in props:
            conn.execute(text("DELETE FROM property_amenities WHERE property_id = :pid AND amenity NOT IN :keep")
                         .bindparams(bindparam("keep", expanding=True)),
                         {"pid": p["property_id"], "keep": p["amenities"]})
        conn.execute(UPSERT_AMENITY, [{"property_id": p["property_id"], "amenity": a}
                                      for p in props for a in p["amenities"]])
        conn.execute(UPSERT_PHOTO, photo_rows)
        conn.execute(text("DELETE FROM availability_blocks WHERE source = 'host' AND property_id IN :ids "
                          "AND availability_id NOT IN :keep")
                     .bindparams(bindparam("ids", expanding=True), bindparam("keep", expanding=True)),
                     {"ids": ids, "keep": block_ids})
        conn.execute(UPSERT_BLOCK, [{**b, "updated": BLOCK_UPDATED} for b in data["availability_blocks"]])


def invalidate_cache(s: InfraSettings, ids: list[int]) -> str:
    try:
        import redis

        r = redis.Redis(host=s.redis_host, port=s.redis_port, password=s.redis_password or None,
                        socket_timeout=2, socket_connect_timeout=2, decode_responses=True)
        keys = [f"property:{i}" for i in ids]
        for i in ids:
            keys.extend(r.scan_iter(match=f"availability:{i}:*", count=500))
        deleted = r.delete(*keys) if keys else 0
        epoch = r.incr("search_epoch")
        return f"Redis cache invalidated ({deleted} keys deleted, search_epoch = {epoch})."
    except Exception as exc:  # noqa: BLE001
        return f"Redis not reachable ({type(exc).__name__}); cached entries expire by TTL."


def main() -> int:
    s = InfraSettings()
    engine = create_engine(s.mysql_url, future=True)
    statements = sql_statements(SCHEMA)
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
    print(f"Applied {SCHEMA.relative_to(ROOT)} ({len(statements)} statements).")

    data = json.loads(SEED.read_text(encoding="utf-8"))
    load(engine, data)
    print(f"Upserted {len(data['properties'])} properties and {len(data['availability_blocks'])} "
          f"availability blocks from {SEED.relative_to(ROOT)} ({data['pool_ref']}).")
    print(invalidate_cache(s, [p["property_id"] for p in data["properties"]]))
    with engine.connect() as conn:
        print(f"{'table':<28}{'rows':>8}")
        for t in TABLES:
            print(f"{t:<28}{conn.execute(text(f'SELECT COUNT(*) FROM {t}')).scalar():>8}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
