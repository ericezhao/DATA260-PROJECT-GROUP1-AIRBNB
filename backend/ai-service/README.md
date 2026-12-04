# Agentic AI & Recommendations Service

**Owner:** Angela Wai
**Port:** 8141 (env `AI_SERVICE_PORT`)
**Swagger:** http://localhost:8141/docs
**Dependencies:** mongodb, redis, kafka

Agentic AI workflows and recommendations coordinated through Kafka.

## Run

```bash
./scripts/start-service.sh ai-service   # from the repository root
```

## Test

```bash
./scripts/run-tests.sh ai-service
```

## Recommendation cache

The cache is off by default. Run the AI worker with
`AI_RECOMMENDATION_CACHE_ENABLED=true` to enable it. The default TTL is 300 seconds
and can be overridden with `AI_RECOMMENDATION_CACHE_TTL_SECONDS`.

Submit the same guest requirements twice, waiting for the first task to reach
`pending_review` before submitting the second one. Verify the first result has
`cache_status: miss` and a debate transcript. The second should have
`cache_status: hit`, a fresh task and trace ID, and `authorized: false`. Its
`cache_source_trace_id` identifies the original debate for auditing. Approval
still applies to the new proposal separately.

Changing the request or candidate snapshot should produce a miss. An unavailable
Redis falls back to normal processing and logs a cache warning. A miss marker
also covers this fallback. The version and snapshot fingerprint protect the
cache from changed logic or inputs, provided the input snapshot itself is fresh.
Bump `CACHE_LOGIC_VERSION` when the recommendation policy changes.

Run the focused tests from the repository root with the AI service and
repository root on `PYTHONPATH`:

```text
python -m pytest -q backend/ai-service/tests/test_recommendation_cache.py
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
