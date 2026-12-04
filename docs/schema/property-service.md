# Property service data store

**Owner:** Sanjana Reddy Katham · **Store:** MySQL (`airbnb_group1` database; the API doc calls this schema `property_db`) and Redis
**Creation script:** [`database/mysql/03_properties.sql`](../../database/mysql/03_properties.sql) · **Sample data:** `scripts/generate_property_seed.py` → `database/seed/properties.json` → `scripts/load_property_seed.py` (see [service README](../../backend/property-service/README.md))
**Writers:** only `property-service` (API and its consumer worker). The booking worker may read `availability_blocks` (read-only). Other services read listings through the API or react to `property.*` / `availability.updated` events.

## Why MySQL for listings

Listings, availability and saved homes are fixed-shape, relational and need guarantees MySQL gives directly:

* **Constraints in the database:** `CHECK` ranges for capacity, bedrooms, bathrooms (0.5 steps), prices and fees;
  `end_date > start_date` on blocks; `UNIQUE (guest_id, property_id)` for saves; `UNIQUE reservation_id` so a booking
  event can never create two blocks; foreign keys with `ON DELETE CASCADE` for child rows.
* **Atomic compare-and-increment** for concurrent writers (`UPDATE ... WHERE version = ?`,
  `UPDATE ... WHERE availability_version = ?`) plus row locks (`SELECT ... FOR UPDATE`) inside one transaction that
  also records the consumer's `property_processed_events` row.
* **Composite B-tree and FULLTEXT indexes** for the search patterns (city + status + price range, amenity lookups,
  date-overlap checks, keyword search), measured in `experiments/`.
* The project rule: MySQL for strongly consistent transactional data such as listings (spec 3.2).

MongoDB would add nothing here: there are no nested or free-form documents (amenities and photos are small child
tables), and multi-document transactions would be needed for every write.

## Why Redis for the cache

Search and detail reads dominate and repeat (the same city/date filters, the same popular listings). Redis gives
sub-millisecond key lookups with per-key TTLs, so the cache bounds staleness on its own even if an invalidation is
lost. It holds only derived data: losing it (restart, eviction, outage) costs latency, never correctness, because
every read falls back to MySQL (`X-Cache: BYPASS`).

## Schema diagram

```mermaid
erDiagram
    PROPERTIES ||--o{ PROPERTY_AMENITIES : has
    PROPERTIES ||--o{ PROPERTY_PHOTOS : shows
    PROPERTIES ||--o{ AVAILABILITY_BLOCKS : "unavailable nights"
    PROPERTIES ||--o{ SAVED_PROPERTIES : "saved by guests"
    PROPERTIES {
        int property_id PK "AUTO_INCREMENT"
        int host_id "user-service host (no cross-service FK)"
        varchar title "5-120"
        text description "up to 5000"
        enum property_type "apartment|house|condo|cabin|private_room|shared_room"
        varchar address_line1 "200"
        varchar city "80"
        char state "2"
        varchar postal_code "10"
        varchar country "60, default USA"
        decimal latitude "9,6"
        decimal longitude "9,6"
        tinyint capacity "1-16"
        tinyint bedrooms "0-20"
        decimal bathrooms "3,1: 0-20 in 0.5 steps"
        decimal nightly_price "10,2: 10.00-10000.00"
        decimal cleaning_fee "10,2: 0.00-1000.00"
        char currency "USD"
        enum status "draft|active|inactive|deleted"
        decimal rating "3,2 NULL until first review"
        int review_count "default 0"
        int version "optimistic lock, starts 1"
        int availability_version "calendar compare-and-increment, starts 1"
        datetime created_datetime "UTC, (6)"
        datetime updated_datetime "UTC, (6), auto-updated"
    }
    PROPERTY_AMENITIES {
        int property_id PK,FK
        enum amenity PK "12 values (API doc 4)"
    }
    PROPERTY_PHOTOS {
        int photo_id PK
        int property_id FK
        tinyint position "1..n, UNIQUE with property_id"
        varchar file_key "pool file, e.g. condo_07.jpg"
        varchar url "/media/properties/{id}/{position}.jpg"
    }
    AVAILABILITY_BLOCKS {
        int availability_id PK
        int property_id FK
        date start_date "inclusive"
        date end_date "exclusive, > start_date"
        enum status "blocked|held|booked"
        enum source "host|booking"
        char reservation_id UK "booking blocks only"
        int guest_id "booking blocks only"
        varchar note "200"
        datetime updated_datetime "UTC, (6)"
    }
    SAVED_PROPERTIES {
        int guest_id PK "user-service guest (no cross-service FK)"
        int property_id PK,FK
        datetime saved_at "UTC, (6)"
    }
    PROPERTY_PROCESSED_EVENTS {
        varchar consumer_group PK
        varchar idempotency_key PK
        timestamp processed_at
    }
    PROPERTY_RESERVATION_STATES {
        char reservation_id PK "booking-service reservation"
        int property_id "listing (no FK; history survives listing removal)"
        enum state "held | booked | released (terminal)"
        varchar last_event "booking.* topic that set the state"
        datetime updated_datetime "UTC, (6)"
    }
```

`property_processed_events` stands alone: it de-duplicates Kafka deliveries (API doc 3.3).
`property_reservation_states` records the furthest state each reservation reached, so booking events that arrive
out of order cannot move it backwards (see [Out-of-order booking events](#out-of-order-booking-events)).

## Indexes and the queries they serve

| Index | Query it serves |
|---|---|
| `properties.PRIMARY (property_id)` | detail, update, delete, every child-row join |
| `properties.idx_city_status_price (city, status, nightly_price)` | search: `WHERE city = ? AND status = 'active' AND nightly_price BETWEEN ? AND ?`. Range scan on the third column; covering for the id list (`EXPLAIN`: `range`, "Using index"). `city` uses the case-insensitive `utf8mb4_0900_ai_ci` collation, so case-insensitive location matching still uses the index |
| `properties.idx_host (host_id, status)` | byHost: `WHERE host_id = ? AND status IN (...)` |
| `properties.ft_title_description FULLTEXT (title, description)` | `search_strategy: fulltext`: `MATCH(title, description) AGAINST (? IN NATURAL LANGUAGE MODE)` |
| `property_amenities.PRIMARY (property_id, amenity)` | load a listing's amenities; `EXISTS (... property_id = p.property_id AND amenity = ?)` per required amenity |
| `property_amenities.idx_amenity_property (amenity, property_id)` | amenity-first lookups ("all listings with pool") when the optimizer drives from the amenity |
| `property_photos.uq_photos_property_position (property_id, position)` | thumbnail (`position = 1`), ordered gallery, media route |
| `availability_blocks.idx_property_dates (property_id, start_date, end_date)` | overlap check `property_id = ? AND start_date < :check_out AND end_date > :check_in` (search date filter, `available_for_dates`, host block validation, calendar windows); also backs the foreign key |
| `availability_blocks.uq_blocks_reservation (reservation_id)` | consumer lookup of a reservation's block; makes a duplicate `booking.pending` impossible |
| `property_reservation_states.PRIMARY (reservation_id)` | consumer: lock the reservation's state row (`SELECT ... FOR UPDATE`) before applying a booking event |
| `property_reservation_states.idx_reservation_states_property (property_id)` | per-listing inspection / cleanup |
| `saved_properties.PRIMARY (guest_id, property_id)` | is_saved check, saved list per guest, duplicate-save protection (409 ALREADY_SAVED) |
| `saved_properties.idx_saved_property (property_id)` | foreign key and cascade on listing removal |

Measured effect (`experiments/index_experiment.py --scale 20000`, 20,240 listings): dropping
`idx_city_status_price` + `idx_amenity_property` turns the main query from `range` over 947 rows into a full scan of
19,705 rows; search p50 24 → 36 ms, p99 50 → 282 ms, throughput 41 → 23 req/s; recreating them restores 25 ms / 43 ms /
41 req/s. On the 240-row seed alone the difference is within noise (17 vs 240 rows examined), which is expected.

## Redis keys

| Key | Value | TTL | Written by | Invalidated by |
|---|---|---|---|---|
| `property:{property_id}` | caller-independent detail (full address, host summary, photos) | 600 s | `/properties/get` on MISS (host fields cached only after a successful user-service lookup) | update, delete, rating change, availability change (DEL after commit) |
| `search:{epoch}:{sha256}` | one result page of the `cached` strategy | 300 s | `/properties/search` on MISS | `INCR search_epoch` on any create/update/delete, availability change or rating change |
| `availability:{property_id}:{start}_{end}` | blocks in a window + listing status/owner | 300 s | `/properties/availability` on MISS | availability change and listing change (SCAN + DEL `availability:{id}:*`) |
| `search_epoch` | integer generation counter | none | `INCR` | — |
| `property_inval:{property_id}` | per-listing invalidation counter | 3600 s | `INCR` by every invalidation of the listing | — |

**Key normalization:** the search hash covers location and q lower-cased, sorted `property_types` / `amenities`,
normalized money (`50` = `50.00`), dates, guests, min_rating, sort, page and page_size; `search_strategy` is not part
of the key.

**Why a global epoch for search:** one listing change can affect any search page (price ranges, sort order, totals).
Finding the affected keys would need a reverse index from listing to cached pages. `INCR search_epoch` is O(1); old
pages become unreachable at once and expire by TTL (measured invalidation cost: p50 1.5 ms for DEL + SCAN/DEL +
INCR). The trade-off is that every change empties the search cache; with listing writes far rarer than searches the
hit ratio stayed at 93-94 % in the strategy experiment.

**Ordering:** invalidation runs **after** the MySQL commit: `INCR property_inval:{id}`, then DEL `property:{id}`,
SCAN + DEL `availability:{id}:*`, `INCR search_epoch`. A reader that loaded the old row just before the commit could
otherwise write it back after the DEL. Detail and availability reads therefore read the counter together with the
cache entry (one `MGET`, before MySQL) and write with a small Lua script that sets the entry only if the counter is
unchanged; search pages are already safe because the epoch is read before the query.

**Redis down:** reads use MySQL (`BYPASS`). An invalidation that fails is remembered in the process (API or worker)
and replayed, plus one extra `INCR search_epoch`, before the next Redis call once Redis answers again, so the first
read after the outage already sees it (Redis persists keys across a restart, so waiting for the TTL is not enough).
A process that restarts while Redis is down loses that memory; therefore the API and the worker delete
`property:*` and `availability:*` and bump `search_epoch` at startup (deferred the same way if Redis is down then).

**Measured** (`experiments/cache_experiment.py`): search p50 13.1 ms MISS → 7.0 ms HIT (1.9×), detail 24.9 → 8.3 ms
(3.0×); price change → next search and detail are MISS with the new price; Redis stopped → 200 BYPASS at MISS-level
latency; restarted → serving HITs again.

## Availability conflict policy (spec 13.3)

**Detection.** Every calendar read returns `availability_version`. A host write sends it back as
`expected_version`, and the service runs, in the same transaction as the block changes:

```sql
UPDATE properties SET availability_version = availability_version + 1
 WHERE property_id = :id AND availability_version = :expected AND status <> 'deleted';
```

0 rows changed → 409 `AVAILABILITY_VERSION_CONFLICT` with `current_version`; the whole request rolls back.

**Which update wins.** The first writer to commit. The row lock taken by the UPDATE makes a concurrent writer wait;
when the winner commits, the waiting UPDATE re-evaluates its `WHERE` against the new version and matches 0 rows. Nothing
is merged silently: the loser must re-read the calendar and decide again (a merge could re-create a block the winner
just removed, or block nights a guest just took). **Booking-sourced blocks always win** over host edits: a host block
may not overlap `held`/`booked` nights and a booking block cannot be unblocked by the host (409
`OVERLAPS_RESERVATION`). The booking consumer locks the listing row (`SELECT ... FOR UPDATE`) and increments
`availability_version` too, so a host who read the calendar before a booking arrived also gets 409.

**Stale reads.** A calendar read (possibly from the 300 s cache, or held in a browser for minutes) can be stale. That
is safe for writes because the version check rejects any write based on it; the cache is deleted after every change,
and open detail pages receive `availability_changed` over the WebSocket within milliseconds. The search date filter
reads the mirror in this table: right after a booking event it may still show the nights as free for a moment (API doc
7.5); the booking worker's `UNIQUE (property_id, night_date)` remains the authority for double booking.

**Ordering.** Booking events are keyed by `property_id`, so one listing's events arrive in order in one partition and
the consumer applies them one by one. Host writes are ordered by commit; `availability_version` gives every applied
change a sequence number, and the WebSocket message carries it so clients ignore out-of-date pushes.

**Retries.** A client retry after 409 must re-read first; resending the same `expected_version` always fails again,
so retries cannot double-apply. Consumer retries (transient DB errors, 1 s / 2 s / 4 s) are idempotent through
`property_processed_events` in the same transaction, and if `availability.updated` cannot be published the
transaction rolls back and the retry starts clean.

**Measured** (`experiments/availability_conflict.py`): 60 trials with 2, 5 and 10 simultaneous writers → exactly one
200 per trial, all others 409 with the correct `current_version`, version +1 per trial; with re-read-and-retry all 5
competing changes were applied once as versions 62-66 in commit order; a host write after a `booking.pending`
(published to Kafka, applied by the worker) got 409, then `OVERLAPS_RESERVATION` on the held nights.

**Host block vs booking hold race.** A booking hold is written to booking-service's `reservation_nights` first and reaches `availability_blocks` only later, through the `booking.pending` consumer, so a host block checked only against `availability_blocks` could commit on nights the booking worker had just held. **Fix:** `availability/update` runs its whole transaction at READ COMMITTED, and after `compare_and_increment` (which holds the listing's `properties` row X lock) each new host block also runs a plain, non-locking read, `SELECT night_date FROM reservation_nights WHERE property_id = ? AND night_date >= ? AND night_date < ? ORDER BY night_date LIMIT 1`, and returns 409 `OVERLAPS_RESERVATION` naming the night (read access agreed with the Booking owner; property-service never writes booking tables). **Lock order:** the `properties` row lock is the only lock that serializes same-listing work. The host takes it X through the version UPDATE; the booking worker, also at READ COMMITTED, takes it with `SELECT ... FOR SHARE`, then reads host blocks in `availability_blocks` with a plain SELECT, inserts its nights and commits. Whoever gets the row first wins; the other waits, and its plain read (a fresh READ COMMITTED snapshot per statement) then sees the winner's committed rows and backs off. **No deadlock:** no gap locks are taken anywhere. Under REPEATABLE READ a locking read (`FOR SHARE`) on `reservation_nights` or `availability_blocks` takes next-key/gap locks that reach into a neighbouring listing's index range, so a host block on one listing and a booking on the next could each lock the gap the other inserts into (MySQL 1213); READ COMMITTED with plain reads locks only the `properties` row, which is different for different listings. **Test:** `./scripts/run-tests.sh property-service` (`tests/test_availability_booking_race.py`: committed hold, hold in flight, host first, 30 same-listing races with exactly one winner each, the isolation level in effect, and 30 simultaneous booking/host-block pairs on neighbouring listings with zero 1213 errors).

## Out-of-order booking events

Kafka keeps the events of one listing in order inside a partition, but the booking events come from two
independent producers (booking-api and booking-worker), so the consumer can see, for example,
`booking.cancelled` before `booking.pending` for the same reservation. Without protection the late pending
event would re-create a hold for a cancelled booking.

**Rule: a reservation only moves forward.** Each event targets a state with a rank:

| Event | Target state | Rank |
|---|---|---|
| `booking.pending` | `held` | 1 |
| `booking.approved` | `booked` | 2 |
| `booking.declined`, `booking.cancelled` (including hold expiry) | `released` | 3, terminal |

In the same transaction as the block change and the `property_processed_events` row, the consumer locks the
reservation's row in `property_reservation_states` (`SELECT ... FOR UPDATE`, inserted when missing). The event is
applied only if its target ranks **higher** than the stored state; otherwise it is skipped: logged as
`event_out_of_order_skipped`, marked processed, offset committed, no block change, no `availability_version`
increment and no `availability.updated`.

| Order received | Result |
|---|---|
| pending → approved → cancelled (normal) | held block → booked → deleted; three `availability.updated` |
| cancelled (or declined) → pending / approved | `released` stored, no block ever created; later events ignored |
| approved → pending | block created as `booked`; the late pending does not downgrade it |
| pending → approved → pending (late duplicate with a new idempotency key) | stays `booked` |
| any event delivered twice (same idempotency key) | second copy skipped by `property_processed_events` |

The calendar version and the WebSocket push change only when an event is applied. A concurrent insert of the same
reservation's state row (two consumer instances during a rebalance) fails on the primary key and is retried, after
which the second instance sees the row and applies the rank rule.

## Events

Produced (key `property_id`, `source_service` `property-service`, trace_id of the HTTP request or consumed event):

| Topic | When | Payload (API doc 7.6) | idempotency_key |
|---|---|---|---|
| `property.created` | create | property_id, host_id, city, property_type, nightly_price, capacity, status | `property.created:{id}` |
| `property.updated` | update that changed something | property_id, host_id, version, changed_fields[], nightly_price / status / amenities when changed | `property.updated:{id}:{version}` |
| `property.deleted` | soft delete | property_id, host_id, deleted_datetime | `property.deleted:{id}` |
| `property.viewed` | guest detail read (best effort) | property_id, guest_id, source `detail`, check_in/check_out if supplied | `property.viewed:{id}:{request_id}` |
| `property.saved` / `property.unsaved` | save / unsave | property_id, guest_id | `property.saved:{id}:guest-{guest_id}-{time}` |
| `availability.updated` | host update or booking mirror change | property_id, availability_version, cause (`host_update`, `booking_pending`, `booking_approved`, `booking_released`), reservation_id (booking causes), unavailable_ranges[] {start_date, end_date} (current and future) | `availability.updated:{id}:{availability_version}` |

State-changing routes publish **before** committing: if Kafka refuses the event the transaction rolls back and the
API returns 503 `BROKER_UNAVAILABLE` (nothing stored). `property.viewed` never fails a read.

**Known limitation (publish before commit):** events are published before the MySQL commit, so Kafka being down stores nothing (503). The reverse gap remains: if the commit itself fails after Kafka accepted the event (MySQL connection lost at commit time), the event is out but the write is not, e.g. a phantom `availability.updated` that makes WebSocket viewers see dates as unavailable that are not blocked, until the next real change. A transactional outbox (write the event to an outbox table in the same transaction, publish it from there afterwards) would close this gap; it is not implemented.

Consumed:

| Group | Topics | Effect |
|---|---|---|
| `property-availability-sync` (worker) | `booking.pending`, `booking.approved`, `booking.declined`, `booking.cancelled` | insert `held` block (reservation_id, guest_id) → `booked` → delete; availability_version + 1; caches invalidated; `availability.updated`; events that would move a reservation backwards are skipped (out-of-order rule above) |
| `property-rating-sync` (worker) | `review.created` | rating = running average including the review (2 decimals), review_count + 1; caches invalidated (listing `version` unchanged so hosts' open edit forms are not invalidated) |
| `property-ws-notifier` (API process) | `availability.updated` | push `availability_changed` to WebSocket viewers of that listing (measured: event → browser p50 6.6 ms, p99 10.3 ms; booking event → browser p50 31 ms) |

Malformed envelopes go to `<topic>.dlq` immediately; payload errors (missing fields, bad dates, rating outside 1-5)
are permanent and dead-lettered; transient failures retry 3 times (shared consumer). Ids must be integers (or `"guest:1001"`
strings): floats and booleans are dead-lettered. `booking.pending` / `booking.approved` for a soft-deleted listing are
skipped (logged, offset committed, no block, no event); releases still apply. A redelivered duplicate is not applied
again, but its listing's caches are invalidated again (the first delivery may have crashed before invalidating).

## Sample rows (from `scripts/load_property_seed.py`)

`properties`

| property_id | host_id | title | property_type | city | capacity | bedrooms | bathrooms | nightly_price | cleaning_fee | status | rating | review_count | version | availability_version |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 501 | Sunny 2BR Condo near Rose Garden | condo | San Jose | 5 | 2 | 1.5 | 237.00 | 70.00 | active | NULL | 0 | 1 | 1 |
| 2 | 502 | Quiet 2BR Apartment near Willow Glen | apartment | San Jose | 6 | 2 | 2.0 | 219.00 | 78.00 | active | 3.95 | 105 | 1 | 1 |
| 205 | 501 | Spacious 2BR Condo near Professorville | condo | Palo Alto | 5 | 2 | 1.5 | 271.00 | 75.00 | active | 5.00 | 75 | 1 | 1 |

`property_amenities` (property 1): `wifi, kitchen, parking, washer, heating, pool, workspace, tv, ev_charger`

`property_photos`

| photo_id | property_id | position | file_key | url |
|---|---|---|---|---|
| 1 | 1 | 1 | condo_07.jpg | /media/properties/1/1.jpg |
| 2 | 1 | 2 | condo_05.jpg | /media/properties/1/2.jpg |

`availability_blocks`

| availability_id | property_id | start_date | end_date | status | source | reservation_id | guest_id | note |
|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 2027-01-16 | 2027-01-23 | blocked | host | NULL | NULL | Family visit |
| 2 | 4 | 2026-12-19 | 2026-12-26 | blocked | host | NULL | NULL | Repairs |
| (consumer) | 1 | 2026-12-18 | 2026-12-20 | booked | booking | e95eef90-bc85-4786-86f0-474eb272fb2f | 1001 | NULL |

`saved_properties`: `(guest_id 1001, property_id 205, saved_at 2026-11-29 21:56:20.000000)`

`property_processed_events`: `(property-availability-sync, booking.pending:e95eef90-bc85-4786-86f0-474eb272fb2f, 2026-11-29 21:48:30)`
