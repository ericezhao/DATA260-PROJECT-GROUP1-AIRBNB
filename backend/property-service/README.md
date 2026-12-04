# Property & Search Service

**Owner:** Sanjana Reddy Katham · **Port:** 8111 (`PROPERTY_SERVICE_PORT`) · **Swagger:** http://localhost:8111/docs
**Stores:** MySQL (`properties`, `property_amenities`, `property_photos`, `availability_blocks`, `saved_properties`,
`property_processed_events`), Redis (detail, search and availability cache)
**Produces:** `property.created`, `property.updated`, `property.deleted`, `property.viewed`, `property.saved`,
`property.unsaved`, `availability.updated`
**Consumes:** `booking.pending`, `booking.approved`, `booking.declined`, `booking.cancelled`, `review.created`

Listings, photos, availability, saved homes and search. Contract: API design document section 7.
Clients call the service directly: `http://localhost:8111/api/v1/properties/<action>` (no gateway).
Schema diagram, indexes, cache design, conflict policy and sample rows: [`docs/schema/property-service.md`](../../docs/schema/property-service.md).

## Endpoints

| Route | Auth | Notes |
|---|---|---|
| `POST /api/v1/properties/create` | host | 201; host_id from the token; status draft/active; optional amenities and pool `photos`; `property.created`; search epoch + 1 |
| `POST /api/v1/properties/get` | any role | detail + photos; visibility and address privacy; dates → `available_for_dates`, `price_estimate`; `X-Cache`; `property.viewed` for guests |
| `POST /api/v1/properties/update` | owning host | `version` required → 409 `VERSION_CONFLICT` with `current_version`; 422 `FIELD_NOT_EDITABLE`; `property.updated` with `changed_fields`; cache invalidated after commit |
| `POST /api/v1/properties/delete` | owning host | 204 soft delete; 409 `PROPERTY_HAS_UPCOMING_RESERVATIONS` while future held/booked blocks exist; `property.deleted` |
| `POST /api/v1/properties/search` | any role | filters, sorts, paging, `q`, strategies `indexed` / `fulltext` / `cached`; `search_meta`; `X-Cache` |
| `POST /api/v1/properties/byHost` | host | own listings incl. draft/inactive; `q`, `status[]`, `city`; `upcoming_booked_nights`; not cached |
| `POST /api/v1/properties/save` | guest | 201; 409 `ALREADY_SAVED`; 404 for missing/hidden listings; `property.saved` |
| `POST /api/v1/properties/unsave` | guest | 204; 404 `SAVED_PROPERTY_NOT_FOUND`; `property.unsaved` |
| `POST /api/v1/properties/saved` | guest | newest first; deleted listings omitted |
| `POST /api/v1/properties/availability` | any role | window ≤ 365 days; owner sees ids/status/source, others `unavailable` ranges; cached 300 s |
| `POST /api/v1/properties/availability/update` | owning host | atomic block/unblock; compare-and-increment `availability_version` → 409 `AVAILABILITY_VERSION_CONFLICT`; 409 `OVERLAPS_RESERVATION`; 404 `AVAILABILITY_NOT_FOUND`; `availability.updated` |
| `WS /ws/properties/{id}/availability?token=<jwt>` | any role | `availability_changed` pushes; close 4401 bad token, 4404 unknown/hidden listing |
| `GET /media/properties/{id}/{position}.jpg` | public | listing photo (also HEAD) |
| `GET /media/pool/{file_key}` | public | pool photo preview for the listing editor |

State-changing routes publish their event before committing: if Kafka is down they return 503 `BROKER_UNAVAILABLE`
and store nothing. Search and byHost report every invalid filter as 422 `INVALID_FILTER`.

**Known limitation (publish before commit):** events are published before the MySQL commit, so Kafka being down stores nothing (503). The reverse gap remains: if the commit itself fails after Kafka accepted the event (MySQL connection lost at commit time), the event is out but the write is not, e.g. a phantom `availability.updated` that makes WebSocket viewers see dates as unavailable that are not blocked, until the next real change. A transactional outbox (write the event to an outbox table in the same transaction, publish it from there afterwards) would close this gap; it is not implemented.

**Cache consistency:** detail and availability reads note the listing's `property_inval:{id}` counter before reading
MySQL and write Redis only if it is unchanged, so a read racing a write never re-caches the old row. Invalidations
missed while Redis is down are replayed as soon as it answers again; the API and the worker drop `property:*` and
`availability:*` and bump `search_epoch` when they start.

**Rate limit (API doc 2.6):** every `/api/v1` route counts against one budget of 100 requests per minute per user
(keyed by the token's actor, e.g. `guest:1001`; Redis fixed window `ratelimit:{actor}:{minute}`). Over the limit →
429 `RATE_LIMITED` with `fields.retry_after_seconds`. Requests without a valid token are not counted (they get 401).
If Redis is unavailable requests are allowed. Media, health and WebSocket routes are exempt.

## Run

```bash
./scripts/infra.sh up                                      # MySQL, MongoDB, Redis, Kafka
PYTHONPATH=. .venv/bin/python scripts/load_property_seed.py   # tables + sample data (safe to re-run)
./scripts/start-service.sh user-service                     # optional: host names in /properties/get
./scripts/start-service.sh property-service                 # API on :8111 (+ property-ws-notifier consumer)
cd backend/property-service && PYTHONPATH=.:../.. ../../.venv/bin/python -m app.workers   # consumers (separate terminal)
```

* **Worker** (`python -m app.workers`): consumer groups `property-availability-sync` (`booking.pending/approved/
  declined/cancelled` → `availability_blocks` mirror, Redis invalidation, `availability.updated`) and
  `property-rating-sync` (`review.created` → rating, review_count). Each event is applied once: the
  `(consumer_group, idempotency_key)` row in `property_processed_events` is written in the same transaction.
  Malformed events go to `<topic>.dlq`; transient errors retry 1 s / 2 s / 4 s.
* **Out-of-order booking events:** a reservation only moves forward: `held` (pending) < `booked` (approved) <
  `released` (declined/cancelled, terminal). The furthest state per reservation is kept in
  `property_reservation_states`, locked in the same transaction; an event whose state does not rank higher is skipped
  (logged `event_out_of_order_skipped`, offset committed, no calendar change, no `availability.updated`). So a
  `booking.cancelled` processed before `booking.pending` leaves no hold, and `booking.approved` before
  `booking.pending` creates the block as `booked` and the late pending is ignored. Details:
  [schema doc](../../docs/schema/property-service.md#out-of-order-booking-events).
* **WebSocket**: the API process runs the `property-ws-notifier` consumer of `availability.updated` in a background
  thread and pushes `{type: "availability_changed", property_id, availability_version, unavailable_ranges, trace_id,
  event_timestamp}` to viewers. Disable with `PROPERTY_WS_NOTIFIER=0`. With several API instances, give each one its
  own group with `PROPERTY_WS_GROUP_SUFFIX` (members of one group split the partitions).
* **Stand-in producer** (booking-service and review-service do not publish yet):
  `PYTHONPATH=. .venv/bin/python backend/property-service/experiments/publish_event.py booking.pending --property-id 1`
  (also `booking.approved|declined|cancelled --reservation-id <uuid>`, `review.created --rating 4`, `--copies 2` for a
  duplicate, `--malformed` for a DLQ case).

Settings (repository-root `.env` or environment):

| Variable | Default | Use |
|---|---|---|
| `PROPERTY_SERVICE_PORT` | `8111` | API port |
| `USER_SERVICE_URL` | `http://localhost:8101` | host name / verification status lookup |
| `PROPERTY_MEDIA_POOL` | `backend/property-service/media/pool` | folder the listing photos are served from |
| `PROPERTY_WS_NOTIFIER` | `1` | run the WebSocket notifier consumer in the API process |
| `PROPERTY_RATE_LIMIT_PER_MINUTE` | `100` | per-user requests per minute on `/api/v1` routes (API doc 2.6); `0` disables it (load experiments) |

## Database

Schema: [`database/mysql/03_properties.sql`](../../database/mysql/03_properties.sql) (InnoDB, utf8mb4,
`CREATE TABLE IF NOT EXISTS`, safe to re-run). MySQL runs it automatically only on an **empty** volume; the seed
loader below applies it to an existing volume.

| Table | Key points |
|---|---|
| `properties` | `version` (optimistic lock for updates), `availability_version` (compare-and-increment for availability updates); CHECK constraints for capacity 1-16, bedrooms 0-20, bathrooms 0-20 in 0.5 steps, nightly_price 10.00-10000.00, cleaning_fee 0.00-1000.00, currency USD; indexes `idx_city_status_price (city, status, nightly_price)`, `idx_host (host_id, status)`, `FULLTEXT ft_title_description (title, description)` |
| `property_amenities` | PK `(property_id, amenity)`, index `(amenity, property_id)`; the 12 amenities of API doc section 4 |
| `property_photos` | `UNIQUE (property_id, position)`; `file_key` = pool file, `url` = `/media/properties/<id>/<position>.jpg` |
| `property_reservation_states` | PK `reservation_id`; furthest state per reservation (`held` < `booked` < `released`) used to ignore out-of-order booking events |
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

## `POST /api/v1/properties/search`

Any signed-in role. Body (all optional): `location`, `q`, `check_in`, `check_out`, `guests`, `price_min`, `price_max`,
`property_types[]`, `amenities[]`, `min_rating`, `sort`, `page`, `page_size`, `search_strategy`.

| Rule | Behaviour |
|---|---|
| Filters | Combined with AND. `location` = city, case-insensitive (column collation, so the `(city, status, nightly_price)` index is used); `guests` <= capacity; price range on `nightly_price` (inclusive); `property_types` any of; **every** listed amenity present; `min_rating` (unrated listings never match); only `active` listings |
| `q` (team addition) | 1-100 chars on title and description: `LIKE '%q%'` (wildcards escaped) for `indexed`/`cached`, `MATCH(title, description) AGAINST (q IN NATURAL LANGUAGE MODE)` for `fulltext` |
| Dates | Both or neither; `check_in` today or later; `check_out` after `check_in`; listings with any overlapping blocked/held/booked block (`start_date < check_out AND end_date > check_in`) are excluded; items then carry `total_before_fees` = nightly_price x nights + cleaning_fee; range over 365 days → 400 `DATE_RANGE_TOO_LONG` |
| Sort | `relevance` (default: rating desc, review_count desc), `price_asc`, `price_desc`, `rating`; ties by property_id |
| Paging | `page` >= 1, `page_size` 1-100; response `items, page, page_size, total, total_pages, search_meta {strategy, cache, query_ms}`; `thumbnail_url` = position-1 photo |
| Strategies | `indexed`, `fulltext` (never use Redis → `X-Cache: BYPASS`), `cached` (default) = indexed + Redis |
| Cache | Key `search:{search_epoch}:{sha256 of normalized filters}` (location/q lower-cased, lists sorted, money normalized; strategy excluded), TTL 300 s, `X-Cache: MISS` then `HIT`. Any listing or availability change runs `INCR search_epoch` after the MySQL commit, so older keys are never read again and expire by TTL. Redis down → MySQL, `X-Cache: BYPASS`, still 200 |
| Errors | Any invalid body (unknown field, wrong type, bad enum, `price_min > price_max`, dates) → 422 `INVALID_FILTER` with `error.fields` |

The seed loader also runs `INCR search_epoch` and deletes `property:{id}` for the seed listings after a reload.

## Experiments (reproducible evidence)

Install the extra libraries once: `.venv/bin/pip install -r backend/property-service/experiments/requirements.txt`.
Run from the repository root with the infrastructure, the API (:8111) and the worker running.

**Start the API with the rate limit disabled for load experiments:**

```bash
PROPERTY_RATE_LIMIT_PER_MINUTE=0 ./scripts/start-service.sh property-service
```

The experiments send hundreds of requests per minute as one user, which the default limit (100 per minute per user,
API doc 2.6) would turn into 429 responses. Every script reads the running service's limit from `GET /` before it
starts and stops with an explanation if the limit is on and its planned request count exceeds it. Every script prints
the exact command, dataset size and machine details, and writes CSV + PNG + a `*_run.json` to `experiments/results/`.
`--scale N` adds N synthetic active listings (host 9999) for the duration of a run and always removes them;
afterwards (and after `availability_conflict.py` removes its listing) `properties.AUTO_INCREMENT` is reset to
`MAX(property_id) + 1` (241 on the plain seed), so the next real listing has no ID gap.

| Script | Spec | Command | Result (M1 MacBook, 8 GB, Docker; 240-listing seed unless noted) |
|---|---|---|---|
| `cache_experiment.py` | 13.9 | `PYTHONPATH=. .venv/bin/python backend/property-service/experiments/cache_experiment.py --requests 300` | search p50 13.1 ms MISS → 7.0 ms HIT; detail 24.9 → 8.3 ms; price update → next search and detail MISS with the new price; invalidation p50 1.5 ms; Redis stopped → 200 `BYPASS` |
| `search_strategies.py` | 13.8, 9 | `... search_strategies.py --concurrency 1 10 50 --requests 400` and `--scale 20000` | 0 % errors; cached 125 / 355 / 367 req/s vs indexed 54 / 221 / 202 at c = 1 / 10 / 50; at 20k listings fulltext keyword p50 244 ms vs LIKE 81 ms (c = 10), cached flat ≈ 7 ms at c = 1 with MySQL CPU near idle |
| `index_experiment.py` | 9 | `... index_experiment.py --requests 300` and `--scale 20000` | 20k listings: rows examined 947 → 19,705 without indexes; p50 24 → 36 ms, p99 50 → 282 ms, throughput 41 → 23 req/s; recreated → 25 ms / 43 ms / 41 req/s |
| `availability_conflict.py` | 13.3 | `... availability_conflict.py --trials 20 --writers 2 5 10` | 60/60 trials exactly one 200, others 409 with correct `current_version`; retry policy applies 5/5 changes as consecutive versions; stale read after a booking event → 409 |
| `broker_down_check.py` | API doc 14 | `... broker_down_check.py` (stops and restarts the local Kafka container) | Kafka stopped → create and update 503 `BROKER_UNAVAILABLE` in < 60 ms, MySQL unchanged; Kafka healthy again in 7 s → create 201 and `property.created` on the topic; worker and WebSocket notifier reconnect by themselves (`results/broker_down_check.txt`) |
| `ws_latency.py` | 13.4 | `... ws_latency.py --events 100 --viewers 5` | 1000/1000 pushes received in version order; event → UI p50 6.6 ms, p99 10.3 ms; booking event → UI p50 31 ms |

How to read them, and the trade-offs:

* **Cache:** a HIT skips five SQL queries (count, page, amenities, thumbnails, host lookup), so the gain is largest for
  detail. The global search epoch keeps invalidation O(1) and stale-free at the cost of emptying the search cache on any
  listing change; the hit ratio still stayed at 93-94 %. With Redis down the service keeps answering from MySQL at
  MISS latency. After `docker start` Redis reloaded its snapshot from disk, so the first requests were already HITs:
  invalidation still guards correctness, because every key read after a write was deleted or re-epoched after that write.
* **Strategies:** use `cached` for the repeated, filter-driven searches of the UI (best latency and throughput, MySQL CPU
  almost idle). Use `indexed` when results must reflect the very latest commit without a cache. `fulltext` pays off
  for selective words in long text; for common words with a selective city/price filter, the composite index plus
  `LIKE` reads fewer rows. The synthetic descriptions use a small vocabulary, which favours `LIKE`; that bias is noted
  in the result. At c = 50 the single uvicorn process (not MySQL) caps throughput at about 200-370 req/s.
* **Indexes:** on 240 rows a full scan is as fast as an index; the gap appears with data volume and under load (tail
  latency, throughput). `idx_property_dates` is not dropped in the experiment because it is the only index backing the
  `availability_blocks` foreign key.
* **Conflicts:** first committer wins and the loser re-reads (no silent merge); details in the schema doc.
* **Host block vs booking hold race:** A booking hold is written to booking-service's `reservation_nights` first and reaches `availability_blocks` only later, through the `booking.pending` consumer, so a host block checked only against `availability_blocks` could commit on nights the booking worker had just held. **Fix:** `availability/update` runs its whole transaction at READ COMMITTED, and after `compare_and_increment` (which holds the listing's `properties` row X lock) each new host block also runs a plain, non-locking read, `SELECT night_date FROM reservation_nights WHERE property_id = ? AND night_date >= ? AND night_date < ? ORDER BY night_date LIMIT 1`, and returns 409 `OVERLAPS_RESERVATION` naming the night (read access agreed with the Booking owner; property-service never writes booking tables). **Lock order:** the `properties` row lock is the only lock that serializes same-listing work. The host takes it X through the version UPDATE; the booking worker, also at READ COMMITTED, takes it with `SELECT ... FOR SHARE`, then reads host blocks in `availability_blocks` with a plain SELECT, inserts its nights and commits. Whoever gets the row first wins; the other waits, and its plain read (a fresh READ COMMITTED snapshot per statement) then sees the winner's committed rows and backs off. **No deadlock:** no gap locks are taken anywhere. Under REPEATABLE READ a locking read (`FOR SHARE`) on `reservation_nights` or `availability_blocks` takes next-key/gap locks that reach into a neighbouring listing's index range, so a host block on one listing and a booking on the next could each lock the gap the other inserts into (MySQL 1213); READ COMMITTED with plain reads locks only the `properties` row, which is different for different listings. **Test:** `./scripts/run-tests.sh property-service` (`tests/test_availability_booking_race.py`: committed hold, hold in flight, host first, 30 same-listing races with exactly one winner each, the isolation level in effect, and 30 simultaneous booking/host-block pairs on neighbouring listings with zero 1213 errors).

## Test

```bash
./scripts/run-tests.sh property-service
```

Tests use the real Docker MySQL (FULLTEXT, CHECK constraints and row locks are MySQL features). They create their
own listings (host 9001+, city `Testville …`) and delete them afterwards, then reset `properties.AUTO_INCREMENT` to
`MAX(property_id) + 1` at the end of the session; Redis, Kafka and user-service are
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
| `app/workers/` | Kafka consumers (`python -m app.workers`) |
| `app/realtime/` | WebSocket hub and the `property-ws-notifier` consumer |
| `experiments/` | evidence scripts, stand-in event publisher, `results/` |
| `media/pool/` | listing photo pool and `CREDITS.md` |
| `tests/` | pytest tests |
