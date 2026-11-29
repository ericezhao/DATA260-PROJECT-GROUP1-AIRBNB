# Property & Search Service

**Owner:** Sanjana Reddy Katham · **Port:** 8111 (`PROPERTY_SERVICE_PORT`) · **Swagger:** http://localhost:8111/docs
**Stores:** MySQL (`properties`, `property_amenities`, `property_photos`, `availability_blocks`, `saved_properties`,
`property_processed_events`), Redis (detail, search and availability cache)
**Produces:** `property.created`, `property.updated`, `property.deleted`, `property.viewed`, `property.saved`,
`property.unsaved`, `availability.updated`
**Consumes:** `booking.pending`, `booking.approved`, `booking.declined`, `booking.cancelled`, `review.created`

Listings, photos, availability, saved homes and search. Contract: API design document section 7.
Clients call the service directly: `http://localhost:8111/api/v1/properties/<action>` (no gateway).

## Run

```bash
./scripts/infra.sh up                                      # MySQL, MongoDB, Redis, Kafka
PYTHONPATH=. .venv/bin/python scripts/load_property_seed.py   # tables + sample data (safe to re-run)
./scripts/start-service.sh user-service                     # optional: host names in /properties/get
./scripts/start-service.sh property-service                 # API on :8111
```

Settings (repository-root `.env` or environment):

| Variable | Default | Use |
|---|---|---|
| `PROPERTY_SERVICE_PORT` | `8111` | API port |
| `USER_SERVICE_URL` | `http://localhost:8101` | host name / verification status lookup |
| `PROPERTY_MEDIA_POOL` | `backend/property-service/media/pool` | folder the listing photos are served from |

## Database

Schema: [`database/mysql/03_properties.sql`](../../database/mysql/03_properties.sql) (InnoDB, utf8mb4,
`CREATE TABLE IF NOT EXISTS`, safe to re-run). MySQL runs it automatically only on an **empty** volume; the seed
loader below applies it to an existing volume.

| Table | Key points |
|---|---|
| `properties` | `version` (optimistic lock for updates), `availability_version` (compare-and-increment for availability updates); CHECK constraints for capacity 1-16, bedrooms 0-20, bathrooms 0-20 in 0.5 steps, nightly_price 10.00-10000.00, cleaning_fee 0.00-1000.00, currency USD; indexes `idx_city_status_price (city, status, nightly_price)`, `idx_host (host_id, status)`, `FULLTEXT ft_title_description (title, description)` |
| `property_amenities` | PK `(property_id, amenity)`, index `(amenity, property_id)`; the 12 amenities of API doc section 4 |
| `property_photos` | `UNIQUE (property_id, position)`; `file_key` = pool file, `url` = `/media/properties/<id>/<position>.jpg` |
| `availability_blocks` | `start_date` inclusive, `end_date` exclusive (`CHECK end_date > start_date`); `status` blocked/held/booked, `source` host/booking; `UNIQUE reservation_id`; index `(property_id, start_date, end_date)` |
| `saved_properties` | PK `(guest_id, property_id)`, index `(property_id)` |
| `property_processed_events` | PK `(consumer_group, idempotency_key)` for consumer de-duplication |

`host_id` and `guest_id` refer to user-service accounts and have no cross-service foreign key. Every other child
table cascades on delete of the listing (listings themselves are only soft-deleted by the API).

## Seed data (shared benchmark pool `benchmark-pool-v1`)

```bash
python3 scripts/generate_property_seed.py                    # writes database/seed/properties.json
PYTHONPATH=. .venv/bin/python scripts/load_property_seed.py   # applies the schema, upserts the JSON, prints row counts
```

* Deterministic (`random.Random(1)`): 240 listings, IDs 1-240, 40 in each of San Jose, Sunnyvale, Cupertino,
  Santa Clara, Mountain View and Palo Alto; hosts 501-506 only (40 each, every host in every city); every property
  type in every city; 230 active and 10 inactive; 24 unrated; 3-9 amenities each; 1-3 photos each; 60 host blocks
  between 2026-12-01 and 2027-03-31.
* The loader uses `INSERT ... ON DUPLICATE KEY UPDATE` with fixed IDs and timestamps, so running it twice leaves
  identical data. It resets the 240 seed listings (and their amenities, photos and host blocks) to the file;
  listings with higher IDs, saved properties and booking-sourced blocks are not touched.
* Sample logins come from user-service (`backend/user-service/README.md`): hosts `daniel.ortiz@seed.group1.dev`
  (501) … `grace.liu@seed.group1.dev` (506), guests `maya.chen@seed.group1.dev` (1001) …, password `SamplePass1`.

## Photo pool and credits

Listing photos are real, freely licensed photos stored once in `media/pool/<property_type>_<nn>.jpg`
(8 per property type, max 1280 px wide, JPEG quality 80, metadata stripped). Each `property_photos` row points to
a pool file through `file_key`; the public URL is `/media/properties/<property_id>/<position>.jpg`.
Photographer, source page and license of every file: [`media/pool/CREDITS.md`](media/pool/CREDITS.md).

`GET /media/properties/{property_id}/{position}.jpg` (also `HEAD`) needs no token because browser `<img>` tags
cannot send one. It returns `image/jpeg` with `Cache-Control: public, max-age=86400`, or 404 `PHOTO_NOT_FOUND`
when the photo does not exist or the listing is deleted.

## Test tokens

From the repository root:

```bash
PYTHONPATH=. .venv/bin/python -c "from shared.auth import create_access_token; print(create_access_token(1001, 'guest'))"
PYTHONPATH=. .venv/bin/python -c "from shared.auth import create_access_token; print(create_access_token(501, 'host'))"
```

Example:

```bash
G=$(PYTHONPATH=. .venv/bin/python -c "from shared.auth import create_access_token; print(create_access_token(1001, 'guest'))")
curl -i -X POST http://localhost:8111/api/v1/properties/get -H "Authorization: Bearer $G" \
  -H 'Content-Type: application/json' -d '{"property_id":1,"check_in":"2026-12-18","check_out":"2026-12-20"}'
```

## `POST /api/v1/properties/get`

Any signed-in role (401 `UNAUTHORIZED` without a valid token). Body `{"property_id", "check_in"?, "check_out"?}`;
unknown fields → 422 `VALIDATION_ERROR`.

| Rule | Behaviour |
|---|---|
| Dates | Optional, but both or neither (API doc section 4): `check_in` today or later, `check_out` after `check_in`, at most 30 nights; otherwise 422 `INVALID_DATE_RANGE` with the offending field in `error.fields` |
| Visibility | `deleted` → 404 `PROPERTY_NOT_FOUND` for everyone; `draft`/`inactive` → 404 except for the owning host |
| Address | Owner and guests with an approved (booked) reservation see `line1, city, state, postal_code, country`; everyone else `city, state, country` |
| Host | `{host_id, name, verification_status}` from user-service `POST /api/v1/hosts/get` with a service token; name and verification_status are `null` if user-service is unavailable (still 200) |
| `is_saved` | Whether the calling guest saved the listing (`false` for other roles) |
| With both dates | `available_for_dates` (no overlapping blocked/held/booked block) and `price_estimate {nights, subtotal, cleaning_fee, total_before_fees}` |
| `photos` | `[{position, url}]` ordered by position (addition to the API doc) |
| Cache | Caller-independent part stored in Redis `property:{id}` for 600 s; `X-Cache: MISS` then `HIT`; Redis down → `BYPASS`, still 200 |
| Event | `property.viewed` for guest callers: payload `{property_id, guest_id, source: "detail", check_in?, check_out?}`, key `property_id`, request trace_id; if Kafka is down the event is logged and the response is still 200 |

## Test

```bash
./scripts/run-tests.sh property-service
```

Tests use the real Docker MySQL (FULLTEXT, CHECK constraints and row locks are MySQL features). They create their
own listings (host 9001+, city `Testville …`) and delete them afterwards; Redis, Kafka and user-service are
replaced with in-memory fakes. Tests that need MySQL are skipped if it is not reachable.

## Layout

| Folder | Contents |
|---|---|
| `app/routes/` | HTTP layer (`properties.py`, `media.py`, `health.py`) |
| `app/schemas/` | request/response models and validation |
| `app/services/` | business rules, user-service host lookup |
| `app/repositories/` | data access layer (all SQL, parameterized) |
| `app/models/` | SQLAlchemy entities |
| `app/cache/` | Redis cache-aside helpers and key names |
| `app/kafka/` | event builders and the Kafka publisher |
| `media/pool/` | listing photo pool and `CREDITS.md` |
| `tests/` | pytest tests |
