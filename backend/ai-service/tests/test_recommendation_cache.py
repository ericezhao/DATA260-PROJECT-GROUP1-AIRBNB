
from collections import deque
from uuid import uuid4

from redis.exceptions import ConnectionError

from app.kafka import recommendation_worker as worker_module
from shared.kafka.envelope import new_event


class FakeRedis:
    def __init__(self):
        self.entries = {}
        self.available = True

    def get(self, key):
        if not self.available:
            raise ConnectionError("test outage")
        return self.entries.get(key, (None, None))[0]

    def set(self, key, value, *, ex):
        if not self.available:
            raise ConnectionError("test outage")
        self.entries[key] = (value, ex)
        return True


class EventQueue:
    def __init__(self):
        self.events = deque()

    def publish(self, topic, event, *, key):
        assert topic == event.event_type and key == event.trace_id
        self.events.append(event)


class TaskStore:
    def __init__(self):
        self.tasks = {}

    def get_task(self, task_id):
        return self.tasks[task_id]

    def save_plan(self, task_id, trace_id, steps):
        self.tasks[task_id].setdefault("plan", {"steps": steps})

    def save_cache_selection(self, task_id, cached):
        return self.tasks[task_id].setdefault("cache_selection", cached)

    def complete_step(self, task_id, index, phase):
        self.tasks[task_id]["plan"]["steps"][index]["status"] = "complete"

    def record_debate_message(self, task_id, event):
        self.tasks[task_id]["debate_messages"].append(event)
        return True

    def record_vote(self, task_id, event):
        self.tasks[task_id]["votes"].append({**event["payload"], "event_id": event["event_id"]})
        return True

    def save_reflection(self, task_id, reflection):
        self.tasks[task_id]["reflection"] = reflection

    def save_result(self, task_id, event):
        self.tasks[task_id]["status"] = event["payload"]["status"]


def run_task(worker, store, publisher, *, budget=250, submit=True):
    task_id, trace_id = uuid4(), str(uuid4())
    request = {
        "text": (
            f"I need a two-night stay in San Jose for two people, under ${budget} per night, "
            "with parking and a kitchen, and a rating of at least 4.5."
        ),
        "check_in": "2027-01-15",
        "check_out": "2027-01-17",
    }
    store.tasks[task_id] = {
        "request": request, "trace_id": trace_id, "status": "queued",
        "debate_messages": [], "votes": [],
    }
    incoming = new_event(
        "ai.requests", source_service="ai-service", actor_id="guest:1001",
        entity_type="ai_task", entity_id=str(task_id), trace_id=trace_id, payload=request,
    )
    worker.handle(incoming)
    if not submit:
        return incoming
    events = []
    while publisher.events:
        event = publisher.events.popleft()
        events.append(event)
        worker.handle(event)
    return events


def test_cache_miss_hit_and_invalidation(monkeypatch):
    redis, store, publisher = FakeRedis(), TaskStore(), EventQueue()
    worker = worker_module.RecommendationWorker(store, publisher)
    monkeypatch.setattr(worker_module, "get_redis", lambda: redis)
    monkeypatch.setattr(worker_module.settings, "ai_recommendation_cache_enabled", True)
    monkeypatch.delenv("AI_CANDIDATE_POOL_FILE", raising=False)

    cold = run_task(worker, store, publisher)
    warm = run_task(worker, store, publisher)
    assert any(event.event_type == "debate.round.2" for event in cold)
    assert cold[-1].payload["cache_status"] == "miss"
    assert len(warm) == 1 and warm[0].event_type == "ai.results"
    result = warm[0]
    assert result.payload["cache_status"] == "hit"
    assert result.payload["ranked_property_ids"] == cold[-1].payload["ranked_property_ids"]
    assert result.payload["status"] == "pending_review"
    assert result.payload["authorized"] is False
    assert "human_decision" not in result.payload and "votes" not in result.payload
    assert result.payload["cache_source_trace_id"] == cold[-1].trace_id
    assert result.trace_id != cold[-1].trace_id
    assert result.entity.entity_id != cold[-1].entity.entity_id
    assert result.event_id != cold[-1].event_id
    assert next(iter(redis.entries.values()))[1] == 300

    changed_budget = run_task(worker, store, publisher, budget=249)
    assert changed_budget[-1].payload["cache_status"] == "miss"

    original_pool = worker_module.candidate_pool
    def changed_pool(requirements):
        rows = original_pool(requirements)
        rows[0]["available_nights"] = rows[0]["available_nights"][:-1]
        return rows

    monkeypatch.setattr(worker_module, "candidate_pool", changed_pool)
    changed_availability = run_task(worker, store, publisher)
    assert changed_availability[-1].payload["cache_status"] == "miss"
    assert "property-a" not in changed_availability[-1].payload["ranked_property_ids"]


def test_cache_disabled_outage_and_hit_replay(monkeypatch):
    redis, store, publisher = FakeRedis(), TaskStore(), EventQueue()
    worker = worker_module.RecommendationWorker(store, publisher)
    monkeypatch.setattr(worker_module, "get_redis", lambda: redis)
    monkeypatch.delenv("AI_CANDIDATE_POOL_FILE", raising=False)
    monkeypatch.setattr(worker_module.settings, "ai_recommendation_cache_enabled", False)
    assert run_task(worker, store, publisher)[-1].payload["cache_status"] == "disabled"
    assert not redis.entries

    monkeypatch.setattr(worker_module.settings, "ai_recommendation_cache_enabled", True)
    redis.available = False
    assert run_task(worker, store, publisher)[-1].payload["status"] == "pending_review"
    redis.available = True
    run_task(worker, store, publisher)

    incoming = run_task(worker, store, publisher, submit=False)
    original = publisher.events.popleft()
    redis.entries.clear()
    redis.available = False
    worker.handle(incoming)
    replay = publisher.events.popleft()
    assert replay.payload == original.payload
    assert replay.idempotency_key == original.idempotency_key
    assert not publisher.events
