"""Measure synchronous or Kafka-backed recommendations with HTTP or WebSocket completion."""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from hashlib import sha256
from itertools import cycle, islice
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from redis import Redis

from app.schemas.recommendations import RecommendationRequest
from app.services.recommendation_cache import (
    read_cached_proposal,
    recommendation_cache_key,
    write_cached_proposal,
)
from app.services.recommendations import parse_guest_request, recommend_synchronously
from shared.auth import create_access_token
from shared.config import InfraSettings


def recommend_with_cache(request, listings, redis, snapshot_version, ttl_seconds):
    key = recommendation_cache_key(
        parse_guest_request(request),
        snapshot_version=snapshot_version,
        logic_version="benchmark-sync-v1",
    )
    cached = read_cached_proposal(redis, key)
    if cached is not None:
        return {**cached, "cache_status": "hit"}

    proposal = recommend_synchronously(request, listings)
    write_cached_proposal(redis, key, proposal, ttl_seconds=ttl_seconds)
    return {**proposal, "cache_status": "miss"}


def proposal_ready(task):
    if task["status"] in {"pending_review", "no_match"} and task["proposal"]:
        if task["authorized"] is not False:
            raise RuntimeError(f"Benchmark task {task['task_id']} was authorized.")
        return True
    if task["status"] not in {"queued", "pending_review", "no_match"}:
        raise RuntimeError(f"Task {task['task_id']} reached {task['status']}.")
    return False


def wait_for_websocket(api_url, token, task_id, deadline):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    last_status = "no snapshot received"
    base = urlsplit(api_url.rstrip("/"))
    stream_url = urlunsplit((
        {"http": "ws", "https": "wss"}[base.scheme],
        base.netloc,
        f"{base.path}/api/v1/ai/tasks/{task_id}/stream",
        urlencode({"token": token}),
        "",
    ))

    def remaining():
        seconds = deadline - perf_counter()
        if seconds <= 0:
            raise TimeoutError(f"Timed out waiting for WebSocket proposal for task {task_id}.")
        return seconds

    try:
        with connect(stream_url, open_timeout=remaining(), close_timeout=1) as socket:
            while True:
                task = json.loads(socket.recv(timeout=remaining()))
                if task["task_id"] != task_id:
                    raise RuntimeError(f"WebSocket returned a different task for {task_id}.")
                last_status = task["status"]
                if proposal_ready(task):
                    return task
    except TimeoutError as exc:
        # Probe once with a separate, short deadline. This is diagnostic only.
        status_url = f"{api_url.rstrip('/')}/api/v1/ai/requests/{task_id}"
        diagnostic = Request(status_url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urlopen(diagnostic, timeout=5) as response:
                task = json.load(response)["data"]
            http_status = f"{task['status']} (proposal_present={bool(task.get('proposal'))})"
        except (OSError, ValueError, KeyError, TypeError) as probe_error:
            http_status = f"unavailable ({type(probe_error).__name__})"
        raise TimeoutError(
            f"WebSocket timed out for task {task_id}. "
            f"Last WebSocket status: {last_status}. "
            f"HTTP status after timeout: {http_status}."
        ) from exc
    except ConnectionClosed as exc:
        raise RuntimeError(f"WebSocket closed before proposal for task {task_id}.") from exc


def kafka_recommendation(request, api_url, token, poll_interval, timeout, *, websocket=False):
    endpoint = f"{api_url.rstrip('/')}/api/v1/ai/requests"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    deadline = perf_counter() + timeout

    def exchange(url, body=None):
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for {url}")
        with urlopen(Request(url, data=body, headers=headers), timeout=remaining) as response:
            return json.load(response)["data"]

    accepted = exchange(endpoint, request.model_dump_json().encode("utf-8"))
    task_id = accepted["task_id"]
    if websocket:
        return wait_for_websocket(api_url, token, task_id, deadline)

    task_url = f"{endpoint}/{task_id}"
    while True:
        task = exchange(task_url)
        if proposal_ready(task):
            return task
        sleep(min(poll_interval, max(0, deadline - perf_counter())))


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--property-pool", required=True, type=Path)
    parser.add_argument("--requests", type=positive_int, help="Defaults to one run per case.")
    parser.add_argument("--workers", type=positive_int, default=1)
    parser.add_argument("--configuration", choices=("B", "B+S", "B+S+K", "B+S+K+Other"), default="B")
    parser.add_argument("--cache-ttl", type=positive_int, default=300)
    parser.add_argument("--api-url", default="http://127.0.0.1:8141")
    parser.add_argument("--timeout", type=positive_int, default=120)
    parser.add_argument("--poll-ms", type=positive_int, default=100)
    parser.add_argument("--smoke-test", action="store_true", help="Check one Kafka miss and hit.")
    args = parser.parse_args()
    websocket_enabled = args.configuration == "B+S+K+Other"
    kafka_enabled = args.configuration in {"B+S+K", "B+S+K+Other"}
    if args.smoke_test and not kafka_enabled:
        parser.error("--smoke-test requires a Kafka configuration.")

    dataset = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
    pool_bytes = args.property_pool.read_bytes()
    listings = json.loads(pool_bytes.decode("utf-8-sig"))
    cases = dataset["cases"]
    if not cases or not listings:
        parser.error("The dataset and property pool must both be nonempty.")

    requests = [RecommendationRequest.model_validate(case["request"]) for case in cases]
    request_count = args.requests or len(requests)
    workload = islice(cycle(requests), request_count)

    cache_enabled = args.configuration != "B"
    if kafka_enabled:
        property_ids = {listing["property_id"] for listing in listings}
        token = create_access_token("section7-benchmark", "guest", expires_minutes=120)

        def submit(request):
            task = kafka_recommendation(
                request, args.api_url, token, args.poll_ms / 1000, args.timeout,
                websocket=websocket_enabled,
            )
            ranked = task["proposal"]["payload"].get("ranked_property_ids", [])
            if not property_ids.issuperset(ranked):
                raise RuntimeError(
                    "The Kafka worker returned IDs outside the property pool. "
                    "Check its AI_CANDIDATE_POOL_FILE and restart the worker."
                )
            return task

        if args.smoke_test:
            first, second = submit(requests[0]), submit(requests[0])
            miss, hit = (task["proposal"]["payload"] for task in (first, second))
            if (
                miss["cache_status"] != "miss" or hit["cache_status"] != "hit"
                or hit.get("cache_source_trace_id") != first["trace_id"]
                or first["task_id"] == second["task_id"]
                or first["status"] != "pending_review" or second["status"] != "pending_review"
                or miss["recommended_property"] != hit["recommended_property"]
                or not miss.get("votes") or "votes" in hit
            ):
                raise RuntimeError("Expected a fresh debate followed by its cached proposal.")
            print(json.dumps({
                "configuration": args.configuration,
                "smoke_test": "passed",
                "completion_transport": "websocket" if websocket_enabled else "http_polling",
                "miss_task_id": first["task_id"],
                "hit_task_id": second["task_id"],
                "recommended_property": hit["recommended_property"],
                "status": second["status"],
                "authorized": second["authorized"],
            }, indent=2))
            return

    sync_cache_enabled = args.configuration == "B+S"
    snapshot_version = f"{sha256(pool_bytes).hexdigest()}:{uuid4()}" if sync_cache_enabled else None
    redis_context = nullcontext(None)
    if sync_cache_enabled:
        settings = InfraSettings()
        redis_context = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password or None,
            socket_connect_timeout=2,
            socket_timeout=2,
        )

    with redis_context as redis:
        if redis is not None:
            redis.ping()

        def run_request(request: RecommendationRequest) -> tuple[str, str, float]:
            started = perf_counter()
            if kafka_enabled:
                proposal = submit(request)["proposal"]["payload"]
            elif redis is None:
                proposal = recommend_synchronously(request, listings)
            else:
                proposal = recommend_with_cache(
                    request, listings, redis, snapshot_version, args.cache_ttl
                )
            elapsed_ms = (perf_counter() - started) * 1000
            cache_status = proposal["cache_status"]
            expected = ("hit", "miss") if cache_enabled else ("disabled",)
            if cache_status not in expected or proposal["authorized"] is not False:
                raise RuntimeError("Unexpected cache status or authorization in benchmark result.")
            return proposal["status"], cache_status, elapsed_ms

        started = perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            results = list(executor.map(run_request, workload))
        elapsed = perf_counter() - started

    latencies_by_cache_status = {}
    for _, cache_status, latency in results:
        latencies_by_cache_status.setdefault(cache_status, []).append(latency)
    report = {
        "configuration": args.configuration,
        "cache_status": "enabled" if cache_enabled else "disabled",
        "properties": len(listings),
        "search_cases": len(cases),
        "requests": request_count,
        "workers": args.workers,
        "wall_seconds": round(elapsed, 3),
        "requests_per_second": round(request_count / elapsed, 2),
        "p50_latency_ms": round(median(latency for _, _, latency in results), 2),
        "statuses": dict(Counter(status for status, _, _ in results)),
    }
    if cache_enabled:
        report.update(
            cache_hits=len(latencies_by_cache_status.get("hit", [])),
            cache_misses=len(latencies_by_cache_status.get("miss", [])),
            cache_hit_rate_percent=round(
                100 * len(latencies_by_cache_status.get("hit", [])) / request_count, 2
            ),
            p50_latency_ms_by_cache_status={
                status: round(median(latencies), 2)
                for status, latencies in latencies_by_cache_status.items()
            },
        )
    if sync_cache_enabled:
        report.update(cache_start="cold", cache_ttl_seconds=args.cache_ttl)
    if kafka_enabled:
        report["completion_transport"] = "websocket" if websocket_enabled else "http_polling"
        if not websocket_enabled:
            report["poll_interval_ms"] = args.poll_ms
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
