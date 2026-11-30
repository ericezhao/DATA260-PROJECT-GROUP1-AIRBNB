# Booking & Reservations Service

**Owner:** Venkata Sai Bhavana Yarrapragada
**Port:** 8121 (env `BOOKING_SERVICE_PORT`)
**Swagger:** http://localhost:8121/docs
**Dependencies:** MySQL, Redis, Kafka, and the Property API for live listings and host authorization

Booking requests, approvals, cancellations, and reservation lifecycle.

## Run the integrated module

From the repository root, run `./scripts/setup-env.sh` and
`./scripts/setup-python.sh` for a new local checkout. Configure the root
`.env` with local `MYSQL_*`, `REDIS_*`, and `KAFKA_BOOTSTRAP_SERVERS`
settings. User, Property, and Booking need the same `JWT_SECRET` and Redis
JWT denylist. On the host, set `PROPERTY_SERVICE_URL=http://localhost:8111`
for Booking. User listens on 8101, Property on 8111, Booking on 8121,
and the frontend on 5101 by default. Configure `CORS_ORIGINS` for the
frontend and set `VITE_USER_API_URL`, `VITE_PROPERTY_API_URL`, and
`VITE_BOOKING_API_URL` to the browser-reachable service origins.

Start infrastructure with `./scripts/infra.sh up`. Confirm the target schema
and apply migrations 04–07 in order for an existing volume. Start the User,
Property, and Booking APIs, the Property worker, and all five Booking
background processes listed below. Then run `./scripts/start-frontend.sh`
and open `/bookings`. Check `/health/dependencies` on each API. The
Booking notifier starts in the API process when a client connects.

## Test

```bash
./scripts/run-tests.sh booking-service
```

## Layout

| Folder | Put here |
|---|---|
| `app/routes/` | FastAPI routers (thin HTTP layer) |
| `app/schemas/` | Pydantic request/response models |
| `app/services/` | Business logic |
| `app/models/` | SQLAlchemy models / document shapes |
| `app/database/` | Connection helpers |
| `app/kafka/` | Topic usage, producers, consumers |
| `tests/` | pytest tests |

## Booking database

The Booking service uses the shared MySQL database and owns the six tables in
`database/mysql/04_bookings.sql`. Docker applies the numbered scripts when it
initializes a fresh volume. For an existing volume, run these commands from the
repository root to inspect the target schema first.

```bash
docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' <<'SQL'
SELECT DATABASE();
SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN (
    'reservations', 'reservation_nights', 'reservation_status_history',
    'property_locks', 'idempotency_keys', 'booking_processed_events'
  );
SQL
```

If any of these tables already exist, compare their `SHOW CREATE TABLE` output
with the migration before continuing. Resolve differences with a reviewed
migration. The initial script uses `CREATE TABLE IF NOT EXISTS` and requires
no changes to existing tables, so it can be rerun after a partial application
when the existing definitions match.

```bash
docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' \
  < database/mysql/04_bookings.sql

./scripts/run-tests.sh --integration booking-service
```

The integration tests use configured MySQL and roll back their test data.
Use `get_session_factory().begin()` to group related repository calls in one
transaction. A processing reservation keeps its UUID when the worker supplies
the host and pricing, adds nightly holds, and moves it to `pending_host`.
The worker can move a processing reservation to `rejected` without holds.
Dates are validated against the current UTC date. Price inputs and the 10%
service fee use cent rounding with `ROUND_HALF_UP`.

HTTP idempotency keys are unique across Booking. The record retains the caller,
request hash, and response for 24 hours. The endpoint layer must check the
caller and hash before replay. Expired keys can be reused and the repository
provides explicit cleanup. The processed-event key is scoped to a consumer
group and is written in the same transaction as the corresponding database
changes.

## Booking REST API

The seven authenticated POST actions are documented in Swagger at
`http://localhost:8121/docs`. Set `PROPERTY_SERVICE_URL` to the internal
Property Service base URL when it differs from `http://localhost:8111`.
The Booking adapter calls `POST /api/v1/properties/get`, forwarding the caller's
Bearer token and trace ID. Property ownership checks require a live response.
Guest reads can still show stored booking details with a null property title
when the listing is missing or unavailable. Host list guest names are null
until a suitable User Service profile contract is available.

Booking filters use UTC dates. The host date range filters check-in dates
with inclusive bounds. Guest scopes use the definitions in Section 8.3 of the
API design. The guest's `all` scope also includes accepted processing requests
until the worker writes the reservation or the idempotency record expires.

Each write requires a UUID `Idempotency-Key`. The key row serializes competing
requests. A replay by the original caller returns the stored status and JSON
envelope, including its original metadata. The shared middleware still
echoes the current HTTP attempt's request and trace headers.

## Kafka worker and outbox

Start the existing Group 1 infrastructure with `./scripts/infra.sh up`.
The Compose init job provisions the Booking topics and their DLQs from the
shared topic catalog. Host processes use `KAFKA_BOOTSTRAP_SERVERS=localhost:9091`.
Processes on the Compose network use `KAFKA_BOOTSTRAP_SERVERS=kafka:29092`.

For an existing MySQL volume, complete the Booking schema preflight above and
apply `04_bookings.sql` if needed. Check for the outbox, authorization
receipt, and deletion-fence tables before applying the remaining migrations. If a table
exists, compare its `SHOW CREATE TABLE` output with the migration. The SQL
is additive and fresh Compose volumes apply the numbered files automatically.
An existing volume needs the explicit commands below.

```bash
docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' <<'SQL'
SELECT DATABASE();
SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('booking_outbox', 'booking_request_intents', 'booking_deletion_fences');
SQL

docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' \
  < database/mysql/05_booking_outbox.sql

docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' \
  < database/mysql/06_booking_request_intents.sql

docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' \
  < database/mysql/07_booking_deletion_fences.sql
```

Run each process from the repository root in its own terminal.

```bash
./scripts/start-service.sh booking-service
PYTHONPATH=backend/booking-service:. .venv/bin/python -m app.kafka.worker
PYTHONPATH=backend/booking-service:. .venv/bin/python -m app.kafka.worker guest.deleted
PYTHONPATH=backend/booking-service:. .venv/bin/python -m app.kafka.worker property.deleted
PYTHONPATH=backend/booking-service:. .venv/bin/python -m app.kafka.outbox
PYTHONPATH=backend/booking-service:. .venv/bin/python -m app.kafka.expiration
```

The worker uses a shared service-role JWT for the Property detail endpoint.
Property must support service authentication and provide `available_for_dates`
for requests with a date range. The worker checks listing status, capacity,
and Property-reported availability while holding Booking's MySQL property
lock, then checks Booking's own night holds. A missing availability signal is retried and sent to
`booking.requested.dlq` if retries expire. Booking serializes its own writes
and enforces unique property nights in MySQL. A concurrent host block written
inside Property Service cannot be made atomic with the Booking transaction
through the existing REST interface.

Booking commits a minimal authorization receipt before sending
`booking.requested`. The receipt binds the authenticated actor and exact booking
command by digest and preserves the original trace and timestamp. It stores
no guest message, is invisible to Booking reads, and cannot initiate a booking
on its own. The worker rejects an unprocessed Kafka delivery without a
matching receipt. On upgrade from an older worker, drain the existing
`booking-worker` backlog before switching to receipt validation. A genuinely
unprocessed legacy request without a receipt will go to the DLQ for review.

The API returns `202` after Kafka acknowledges the request and MySQL commits
the HTTP outcome. A failed or unconfirmed send returns `503 BROKER_UNAVAILABLE`
without committing an HTTP processing record. If the broker accepted the
event but its acknowledgment was lost, or if the HTTP transaction fails
after acknowledgment, the worker can recover the authenticated request from
Kafka and its receipt. Retries preserve the reservation UUID, trace, and
logical event key. If a worker already committed the result, an identical
retry can acknowledge the original request without republishing. MySQL and
Kafka commits remain independent. A caller can see an error before My Trips
shows the recovered result. Keep the original idempotency key when retrying.
Proof receipts are retained for retry and replay reconciliation.

Approval, decline, cancellation, and worker outcomes commit an outbox row
with their database changes. Run the dispatcher continuously. It uses
`FOR UPDATE SKIP LOCKED` and dispatches older outstanding events first for
each property. Failed sends retain their payload and retry with bounded
backoff. A crash after broker acknowledgment but before the MySQL delivery
marker commits can resend the same envelope. Consumers must deduplicate by
the logical idempotency key. Inspect `last_error`, `attempts`, and
`next_attempt_at` for a blocked property queue.

```bash
./scripts/run-tests.sh --integration booking-service
RUN_BOOKING_KAFKA=1 ./scripts/run-tests.sh --integration booking-service
```

Use isolated MySQL and Kafka for the second command. It uses the real
`booking-worker` group, publishes test records to the Booking topics, and
uses a controlled Property adapter. Kafka retains the test records under
its normal topic retention policy.

## Account and listing deletion

Run both cleanup commands alongside the request worker and outbox. Kafka group
`booking-guest-cleanup` consumes User Service `guest.deleted` keyed by guest
ID. The payload contains `guest_id` and `deleted_datetime`.
Group `booking-property-cleanup` consumes Property Service
`property.deleted` keyed by property ID. Its payload contains
`property_id`, `host_id` and `deleted_datetime`. Booking verifies the v1
envelope, producer name, actor, entity and deterministic key against the
payload. These checks validate the contract. Producer authentication and
topic write restrictions depend on Kafka deployment ACLs.

Guest deletion cancels processing, pending-host and approved reservations
whose check-in falls after the UTC deletion date. The date restriction
applies to approved stays. The cancellation reason is
`guest_account_deleted`. Property deletion cancels only processing and
pending-host reservations with reason `property_deleted`. Property owns
authorization and its 409 precondition for upcoming held or booked nights.
Terminal reservations and approved stays outside the deletion rules keep
their status and history. The standard Booking detail response suppresses
the guest's free-text message once the guest deletion is applied. Booking
retains internal identifiers for history and event consumers.

Migration 07 creates `booking_deletion_fences` and adds the accepted host ID
to `booking_request_intents`. Request acceptance and
request processing take the guest then property fence, before reservation
or nightly locks. Each deletion takes its corresponding fence, writes a
permanent marker, materializes any matching accepted HTTP processing
snapshots, and commits the marker, status history, hold release and outbox
rows in one transaction. Cleanup takes reservation row locks in UUID order,
then the applicable property locks in ID order. Locks and current status
checks serialize concurrent approval and cancellation. Under replay, a
committed deletion marker prevents duplicate cleanup. A broker-accepted
request without an HTTP snapshot is cancelled on delivery using the host ID
from the authorization receipt. Legacy receipts without a stored owner can
produce a null host ID if no other Booking record supplies it. Kafka delivery can repeat after a broker
ack and before the dispatcher SQL commit. The outbox keeps the same event
ID and property key for each retry, and Booking WebSocket fanout suppresses
recent duplicate cancellations within its running API process.

The cancellation uses the existing event and WebSocket shape. It
includes the deletion reason and prior status and omits free-text Booking
notes. Booking authorizes deleted-listing cancellation notifications and
history reads using the former owner's ID captured in the deletion marker.
Socket connections still enforce JWT validation and revocation. Mutation
authorization continues to use the live Property service.

Use `RUN_BOOKING_KAFKA=1 ./scripts/run-tests.sh --integration booking-service`
with isolated MySQL, migrations 04–07 and an isolated initialized Kafka
broker for full regression. For focused tests, from the repository root run
`RUN_INTEGRATION=1 PYTHONPATH=backend/booking-service:. .venv/bin/python -m
pytest backend/booking-service/tests/test_booking_deletion.py
backend/booking-service/tests/test_booking_socket.py`. Point the database
environment at the migrated test schema before running either command.

Storage errors roll back cleanup and enter the configured shared retry/DLQ
flow. Monitor `guest.deleted.dlq` and `property.deleted.dlq`, and replay
failed valid records after recovery. User and Property currently publish
deletions through their APIs before committing their source transactions.
Booking depends on User and Property to make publication and source state
consistent. A source commit failure after Kafka acknowledges the deletion
can leave Booking's cleanup applied while the source entity is still active. Property's deletion precondition reads the Property projection,
which may lag Booking during concurrent writes. Booking's cleanup preserves
approved reservations for Property deletions as specified.

## Booking frontend and live updates

Open `http://localhost:5101/bookings` using the existing frontend script.
The live listing view accepts a Property ID. The separate
`/bookings?demo=1` preview computes estimates. Local demo JPEGs are optional
and excluded from the release. The search view falls back to its red-and-black
background and the demo gallery shows its no-photo state when they are absent. Live guest and host views use the shared JWT
session and the configured Booking and Property API URLs. The host selector
uses `properties/byHost` and also supports direct ID entry when that list
cannot be loaded. Booking authorization still applies to direct IDs.

The live endpoint is `/ws/bookings?token=<jwt>`. Set
`VITE_BOOKING_WS_URL` to override the address, or let the frontend derive it
from `VITE_BOOKING_API_URL`. Use `wss://` when deploying over HTTPS. Omit the
JWT query string from any reverse-proxy or infrastructure access logs.

Each API process reads new Booking Kafka records independently, with its
own non-committing subscription. It forwards events to its connected guest
or independently verified property host. This does not share offsets with
the booking worker or other consumers. Notifications retain the event's
original trace ID and timestamp. The frontend reconnects with bounded
backoff and re-reads REST state on reconnect. It polls when disconnected
and periodically reconciles even when the socket is connected.

The expiration process uses the persisted `pending_host` history timestamp
as its 24-hour deadline. It rechecks status under a reservation row lock,
then releases nights, writes history, and stages `booking.cancelled` with
`cancellation_reason: hold_expired` in the same transaction. The dispatcher
publishes that event and the socket projects it as `expired`. Multiple
sweep processes can run safely. Host approvals and declines beyond the
deadline return `409 INVALID_STATUS_TRANSITION`, including before the next
sweep. The socket rechecks the shared Redis denylist before delivering
a matching event.

```bash
cd frontend
npm run test:booking
npx playwright install chromium
npm run test:booking:browser
```

The browser tests mock Property and Booking network responses. The Booking
backend integration suite can additionally test Kafka-to-WebSocket delivery
with `RUN_BOOKING_KAFKA=1` and isolated Kafka and MySQL as described above.

## Demo checklist and troubleshooting

Use the repository-root `.env` for the existing MySQL, Kafka, Redis,
Booking, Property, and Vite settings. Use the same `JWT_SECRET` across the
integrated services and set `JWT_EXPIRY_MINUTES=30`. Keep local credentials
out of Git and screenshots. Redis backs the shared JWT denylist, so keep it
available when demonstrating logout. On the host use Booking port 8121,
frontend port 5101, and the Group 1 dependency ports from the root config.
The Booking API hosts the notification consumer automatically after a
WebSocket subscriber connects.

1. Run `./scripts/infra.sh up` and check `./scripts/infra.sh status`. Apply the
   four Booking migrations in the order shown above for an existing volume.
2. Start the User and Property services from the integrated checkout. Use
   two development guest accounts, the development host that owns the
   sample property, and three separate browser sessions.
3. Start the Booking API and all five background processes. Start React using
   `./scripts/start-frontend.sh`. Confirm `/health/dependencies` on port 8121.
4. Sign in as a guest and open `/bookings?property_id=<id>`. Select a
   future stay, review the price, reserve, and wait for **Awaiting host**.
5. Request an overlapping stay as the second guest. Confirm it is rejected.
   In the host session, open **Host reservations**, select the property,
   and approve the first request. In the first guest session, open My Trips
   and verify approval and the saved price breakdown.
6. Cancel the approved future stay as its guest. Verify the status timeline
   and reuse the dates with a new request. Decline the new request as host
   and verify those holds were released.
7. Use the isolated expiration test for a repeatable accelerated deadline.
   It ages test history in the isolated database. Keep production-like
   reservation history intact.

When the Property API is unavailable, use `/bookings?demo=1` for the
visual walkthrough. For an **isolated workflow demo**, run the real
Kafka/MySQL integration test with its controlled Property adapter.

```bash
RUN_BOOKING_KAFKA=1 ./scripts/run-tests.sh --integration booking-service
./scripts/run-tests.sh
```

Prepare a separate test database and isolated Kafka broker before enabling
the Kafka test flag. Fixture numbers and demo images do not identify
live homes. The live client expects `POST /api/v1/properties/get` with
`property_id`, optional `check_in` and `check_out`, and a response with
status, capacity, `host.host_id`, USD prices, and the dated
`available_for_dates` flag. The frontend can use title, address, and
images if supplied. Property host blocks and Booking holds are still
written in independent services. A live Property read under the Booking
lock narrows the race, while a cross-service reservation of availability
requires an agreed Property contract.

If readiness is degraded, check the Docker project and dependency ports
before modifying application settings. A missing Property endpoint or
timeout returns a retryable failure rather than rejecting a stay as
unavailable. For delayed statuses, inspect the Booking worker, expiration
process, outbox dispatcher, and the DLQ. Check the outbox retry fields before
replaying anything. Never reset the shared Kafka group or delete volumes to
recover a demo.

## Property branch compatibility

Stillpoint can open a real listing by ID using `POST /api/v1/properties/get`.
Booking reads the nested `host.host_id`, integer capacity, listing status,
and USD price strings directly. For a selected stay, the same endpoint takes
both `check_in` and `check_out` and returns `available_for_dates` for that
range. Booking checks the range again before first submission and its worker
checks availability before committing holds. Stillpoint loads listing photos
from the Property origin using `photos[].url`, in `photos[].position` order.
The demo remains separate. A missing host name is supported.

Property revision `6ecbc73` was verified with the real APIs and Kafka.
Start its availability worker from that checkout using
`PYTHONPATH=backend/property-service:. python -m app.workers`. The worker
mirrors pending and approval as held and booked. Decline, cancellation,
expiration, and guest deletion release the mirror. Duplicate events do
not increment the availability version twice. A cancellation delivered
before the first pending event records a released marker and leaves no
stale hold. Only seed a verified isolated database because the seed uses
fixed IDs and requires the shared `01_init.sql` bootstrap.

Stillpoint subscribes to `/ws/properties/{property_id}/availability` on
the Property origin and then refreshes authorized REST availability. The
Property notification can precede SQL commit and Redis invalidation, so
Stillpoint delays the refresh briefly and reconciles periodically. A
dated detail lookup can verify a selected range when the calendar-range
endpoint is unavailable. An identical Booking retry keeps its original
key even if the calendar has since reflected that request's own hold.

The release check reproduced a cross-service race. Booking read an
available range from Property. Before Booking committed its hold, the
Property API accepted a host block on those dates. Booking then committed a
pending reservation, and the Property worker projected the overlapping
hold. Booking still prevents competing Booking holds in MySQL. Resolving
the host-block race requires a coordinated availability write contract
between the Property and Booking services. Sanjana owns the Property
host-block and projection paths.

### Messaging and Reviews interoperability

Messaging on port 8131 can forward the party's Bearer JWT to
`POST /api/v1/bookings/get` with a UUID `reservation_id`. This read requires
no idempotency header. Its success envelope carries the canonical
`reservation_id`, numeric `property.property_id`, `guest_id` and (if known)
`host_id`, plus the reservation status. Booking permits the guest or the
verified owning host to read the record through its lifecycle. Messaging
applies its separate host thread policy, allowing only pending-host or
approved reservations. Keep the caller's JWT when invoking Booking and
preserve Booking's authorization error rather than treating it as an outage.

At Messaging branch revision `1bcfa81` (the Messaging code in develop at `2ee1cd5`), REST threads and messages work,
but its existing frontend route is a placeholder. The WebSocket only registers clients. The live retest confirmed that
Messaging maps Booking's 403 for an unrelated host to 503, the unread-only
filter omitted a new unread thread, and `message.sent` lacked payload
`message_id`, `property_id`, and the request trace. A review-eligibility consumer and review event sender
are also absent, so a real Booking approval does not populate eligibility
there. Booking publishes guest, host, listing, dates and reservation identity
on approval and cancellation for that projection. These gaps belong to
Messaging and Reviews. The Booking UI retains the existing app navigation.

## Release regression notes

Run the Booking integration suite with migrations 04–07, Redis and a
provisioned isolated Kafka broker. Run the frontend tests and `npm run
build` from the frontend directory. For User and Property smoke checks,
start real development services and use separate guest and host JWT
sessions. The Chromium suite uses mocked API and socket replies. Live
Chromium was also checked against isolated User, Property, and Booking
services for the listing, photo, reservation, approval and cancellation
flow.

At the reviewed develop revision, the shared infrastructure test in
`tests/integration/test_infrastructure.py` calls `new_event` without
`source_service` and fails before reaching Kafka. A separate round-trip
with a valid shared envelope passed against the same isolated broker.
