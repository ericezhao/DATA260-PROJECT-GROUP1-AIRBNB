#!/usr/bin/env python3
"""Redis cache experiment (spec 13.9, API doc 14 / 17).

    PYTHONPATH=. .venv/bin/python backend/property-service/experiments/cache_experiment.py [--requests 300]

Needs the API on :8111 (./scripts/start-service.sh property-service) and Docker infra. Steps:
  1. Hit vs miss latency for /properties/search (cached strategy) and /properties/get.
     Miss: the key is removed right before the request (search: INCR search_epoch; detail: DEL property:{id}).
     Hit : the same request repeated with the key present.
  2. Stale-data check: HIT, then a host price update, then search + detail must be MISS with the new price.
     The price is restored at the end.
  3. Invalidation cost: latency of the update call, and the Redis work of one invalidation measured directly.
  4. Redis unavailable: `docker stop data260-g1-redis` -> requests still 200 with X-Cache: BYPASS (latency
     measured); `docker start` -> MISS then HIT again. Redis is always restarted, even on failure.
Writes results/cache_*.csv, results/cache_*.png and results/cache_run.json.
"""
import argparse
import statistics
import subprocess
import time
from decimal import Decimal

from common import (require_rate_limit_room, PALETTE, client, header, plt, print_table, redis_client, save_context, summarize, write_csv)

SEARCH = {"location": "San Jose", "guests": 2, "amenities": ["wifi"], "sort": "relevance", "page_size": 20}
DETAIL_ID = 1
HOST_OF_DETAIL = 501


def timed(fn):
    t0 = time.perf_counter()
    r = fn()
    return r, (time.perf_counter() - t0) * 1000


def hit_vs_miss(n: int) -> list[dict]:
    r = redis_client()
    rows = []
    with client() as c:
        search = lambda: c.post("/api/v1/properties/search", json=SEARCH)  # noqa: E731
        detail = lambda: c.post("/api/v1/properties/get", json={"property_id": DETAIL_ID})  # noqa: E731
        for _ in range(5):                                   # warm connections and code paths
            search(), detail()
        for i in range(n):
            r.incr("search_epoch")
            res, ms = timed(search)
            rows.append({"endpoint": "search", "expected": "MISS", "x_cache": res.headers["x-cache"],
                         "status": res.status_code, "latency_ms": round(ms, 3),
                         "server_query_ms": res.json()["data"]["search_meta"]["query_ms"]})
            res, ms = timed(search)
            rows.append({"endpoint": "search", "expected": "HIT", "x_cache": res.headers["x-cache"],
                         "status": res.status_code, "latency_ms": round(ms, 3),
                         "server_query_ms": res.json()["data"]["search_meta"]["query_ms"]})
            r.delete(f"property:{DETAIL_ID}")
            res, ms = timed(detail)
            rows.append({"endpoint": "detail", "expected": "MISS", "x_cache": res.headers["x-cache"],
                         "status": res.status_code, "latency_ms": round(ms, 3)})
            res, ms = timed(detail)
            rows.append({"endpoint": "detail", "expected": "HIT", "x_cache": res.headers["x-cache"],
                         "status": res.status_code, "latency_ms": round(ms, 3)})
    return rows


def stale_check() -> list[dict]:
    steps = []
    with client() as g, client(HOST_OF_DETAIL, "host") as h:
        def snap(label):
            s = g.post("/api/v1/properties/search", json={"location": "San Jose", "page_size": 100})
            d = g.post("/api/v1/properties/get", json={"property_id": DETAIL_ID})
            item = next(i for i in s.json()["data"]["items"] if i["property_id"] == DETAIL_ID)
            steps.append({"step": label, "search_x_cache": s.headers["x-cache"], "search_price": item["nightly_price"],
                          "detail_x_cache": d.headers["x-cache"], "detail_price": d.json()["data"]["nightly_price"],
                          "version": d.json()["data"]["version"]})
            return d.json()["data"]
        snap("1 first read")
        before = snap("2 repeat read (cached)")
        old_price, version = before["nightly_price"], before["version"]
        new_price = f"{Decimal(old_price) + Decimal('11.00'):.2f}"
        up, ms = timed(lambda: h.post("/api/v1/properties/update",
                                      json={"property_id": DETAIL_ID, "version": version, "nightly_price": new_price}))
        assert up.status_code == 200, up.text
        steps.append({"step": f"3 host update {old_price} -> {new_price}", "update_status": up.status_code,
                      "update_ms": round(ms, 2), "version": up.json()["data"]["version"]})
        snap("4 read right after update")
        snap("5 repeat read (cached again)")
        restore = h.post("/api/v1/properties/update", json={"property_id": DETAIL_ID, "version": version + 1,
                                                            "nightly_price": old_price})
        assert restore.status_code == 200, restore.text
        snap(f"6 after restoring {old_price}")
    return steps


def invalidation_cost(n: int) -> dict:
    """Redis work done by one listing change: DEL property:{id} + SCAN/DEL availability:{id}:* + INCR search_epoch."""
    r = redis_client()
    times = []
    for i in range(n):
        r.set(f"property:{DETAIL_ID}", "{}", ex=600)
        for w in range(3):
            r.set(f"availability:{DETAIL_ID}:w{w}", "{}", ex=300)
        t0 = time.perf_counter()
        r.delete(f"property:{DETAIL_ID}")
        keys = list(r.scan_iter(match=f"availability:{DETAIL_ID}:*", count=500))
        if keys:
            r.delete(*keys)
        r.incr("search_epoch")
        times.append((time.perf_counter() - t0) * 1000)
    keys_total = r.dbsize()
    search_keys = sum(1 for _ in r.scan_iter(match="search:*", count=1000))
    return {"invalidation_redis_ms": summarize(times), "redis_keys_total": keys_total,
            "search_keys_present (orphans expire by TTL)": search_keys}


def redis_down(n: int) -> list[dict]:
    rows = []
    with client() as c:
        def burst(phase, count):
            for _ in range(count):
                res, ms = timed(lambda: c.post("/api/v1/properties/search", json=SEARCH))
                rows.append({"phase": phase, "status": res.status_code, "x_cache": res.headers.get("x-cache"),
                             "latency_ms": round(ms, 3)})
                res, ms = timed(lambda: c.post("/api/v1/properties/get", json={"property_id": DETAIL_ID}))
                rows.append({"phase": phase + " (detail)", "status": res.status_code,
                             "x_cache": res.headers.get("x-cache"), "latency_ms": round(ms, 3)})
        burst("redis up", 3)
        subprocess.run(["docker", "stop", "data260-g1-redis"], check=True, capture_output=True)
        try:
            burst("redis stopped", n)
        finally:
            subprocess.run(["docker", "start", "data260-g1-redis"], check=True, capture_output=True)
        for _ in range(30):
            try:
                if redis_client().ping():
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        burst("redis restarted", 3)
    return rows


def chart(rows: list[dict], down: list[dict], path):
    pyplot = plt()
    fig, axes = pyplot.subplots(1, 2, figsize=(11, 4.2))
    ax = axes[0]
    labels, data, colors = [], [], []
    for ep in ("search", "detail"):
        for exp in ("MISS", "HIT"):
            labels.append(f"{ep}\n{exp}")
            data.append([r["latency_ms"] for r in rows if r["endpoint"] == ep and r["expected"] == exp])
            colors.append(PALETTE[exp.lower()])
    bp = ax.boxplot(data, tick_labels=labels, showfliers=False, patch_artist=True)
    for patch, col in zip(bp["boxes"], colors):
        patch.set_facecolor(col)
        patch.set_alpha(0.75)
    ax.set_ylabel("client latency (ms)")
    ax.set_title("Cache MISS vs HIT (box p25-p75, whiskers 1.5 IQR)")
    ax = axes[1]
    phases = list(dict.fromkeys(r["phase"] for r in down if "detail" not in r["phase"]))
    means = [statistics.fmean(r["latency_ms"] for r in down if r["phase"] == p) for p in phases]
    def colour(p):
        xs = {r["x_cache"] for r in down if r["phase"] == p}
        return PALETTE["bypass"] if xs == {"BYPASS"} else PALETTE["hit"] if xs == {"HIT"} else PALETTE["miss"]
    ax.bar(phases, means, color=[colour(p) for p in phases])
    for i, p in enumerate(phases):
        xs = {r["x_cache"] for r in down if r["phase"] == p}
        ax.text(i, means[i], " / ".join(sorted(xs)), ha="center", va="bottom", fontsize=8)
    ax.set_ylabel("mean search latency (ms)")
    ax.set_title("Search with Redis stopped (X-Cache shown)")
    fig.tight_layout()
    fig.savefig(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", type=int, default=300, help="hit/miss pairs per endpoint")
    ap.add_argument("--down-requests", type=int, default=20)
    args = ap.parse_args()
    require_rate_limit_room(4 * args.requests + 4 * args.down_requests + 40)
    ctx = header("Redis cache invalidation (spec 13.9)")

    rows = hit_vs_miss(args.requests)
    write_csv("cache_hit_miss_raw", rows)
    wrong = [r for r in rows if r["x_cache"] != r["expected"]]
    summary = []
    for ep in ("search", "detail"):
        for exp in ("MISS", "HIT"):
            ms = [r["latency_ms"] for r in rows if r["endpoint"] == ep and r["expected"] == exp]
            summary.append({"endpoint": ep, "x_cache": exp, **summarize(ms)})
    for ep in ("search", "detail"):
        miss = next(s for s in summary if s["endpoint"] == ep and s["x_cache"] == "MISS")
        hit = next(s for s in summary if s["endpoint"] == ep and s["x_cache"] == "HIT")
        for s in (miss, hit):
            s["speedup_p50_vs_miss"] = round(miss["p50_ms"] / s["p50_ms"], 2)
    write_csv("cache_hit_miss_summary", summary)
    print(f"\n1) Hit vs miss ({args.requests} pairs per endpoint; header mismatches: {len(wrong)})")
    print_table(summary, ["endpoint", "x_cache", "n", "avg_ms", "p50_ms", "p95_ms", "p99_ms", "speedup_p50_vs_miss"])

    steps = stale_check()
    write_csv("cache_stale_check", steps)
    print("\n2) Stale-data check (property 1 price change)")
    print_table(steps, ["step", "search_x_cache", "search_price", "detail_x_cache", "detail_price", "version",
                        "update_ms"])

    cost = invalidation_cost(200)
    print("\n3) Invalidation cost")
    print(f"   Redis work per listing change (DEL detail + SCAN/DEL availability + INCR epoch): {cost['invalidation_redis_ms']}")
    print(f"   Redis keys after the run: {cost['redis_keys_total']}, of which search pages: "
          f"{cost['search_keys_present (orphans expire by TTL)']} (old epochs are never read again; TTL 300 s)")

    down = redis_down(args.down_requests)
    write_csv("cache_redis_down", down)
    dsum = []
    for phase in dict.fromkeys(r["phase"] for r in down):
        ph = [r for r in down if r["phase"] == phase]
        dsum.append({"phase": phase, "statuses": sorted({r["status"] for r in ph}),
                     "x_cache": sorted({r["x_cache"] for r in ph}), **summarize([r["latency_ms"] for r in ph])})
    write_csv("cache_redis_down_summary", dsum)
    print("\n4) Redis unavailable (docker stop / start data260-g1-redis)")
    print_table(dsum, ["phase", "statuses", "x_cache", "n", "avg_ms", "p50_ms", "p95_ms"])

    chart(rows, down, ctx_path := __import__("common").RESULTS / "cache_latency.png")
    save_context("cache", ctx, {"hit_miss": summary, "stale_check": steps, "invalidation": cost,
                                "redis_down": dsum, "header_mismatches": len(wrong)})
    print(f"\nWrote results/cache_*.csv, {ctx_path.name}, cache_run.json")


if __name__ == "__main__":
    main()
