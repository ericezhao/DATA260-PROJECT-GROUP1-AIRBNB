# Booking & Reservations Service

**Owner:** Venkata Sai Bhavana Yarrapragada
**Port:** 8121 (env `BOOKING_SERVICE_PORT`)
**Swagger:** http://localhost:8121/docs
**Dependencies:** mysql, redis, kafka

Booking requests, approvals, cancellations, and reservation lifecycle.

## Run

```bash
./scripts/start-service.sh booking-service   # from the repository root
```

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
apply `04_bookings.sql` if needed. Check for the outbox and authorization
receipt tables before applying the remaining migrations. If either table
exists, compare its `SHOW CREATE TABLE` output with the migration. The SQL
is additive and fresh Compose volumes apply the numbered files automatically.
An existing volume needs the explicit commands below.

```bash
docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' <<'SQL'
SELECT DATABASE();
SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('booking_outbox', 'booking_request_intents');
SQL

docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' \
  < database/mysql/05_booking_outbox.sql

docker compose -f infrastructure/docker-compose.yml --env-file .env exec -T mysql \
  sh -c 'MYSQL_PWD="$MYSQL_PASSWORD" mysql -u "$MYSQL_USER" "$MYSQL_DATABASE"' \
  < database/mysql/06_booking_request_intents.sql
```

Run each process from the repository root in its own terminal.

```bash
./scripts/start-service.sh booking-service
PYTHONPATH=backend/booking-service:. .venv/bin/python -m app.kafka.worker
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

## Booking frontend and live updates

Open `http://localhost:5101/bookings` using the existing frontend script.
The live listing view accepts a Property ID. The separate
`/bookings?demo=1` preview uses local illustrative photography and prices,
and only computes estimates. Live guest and host views use the shared JWT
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
   three Booking migrations in the order shown above for an existing volume.
2. Start the User and Property services from the integrated checkout. Use
   two development guest accounts, the development host that owns the
   sample property, and three separate browser sessions.
3. Start the four Booking processes listed above. Start React using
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
