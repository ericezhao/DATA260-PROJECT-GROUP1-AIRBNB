#!/usr/bin/env python3
"""Search strategy comparison: indexed vs fulltext vs cached (spec 13.8, spec 9 property search, API doc 17).

    PYTHONPATH=. .venv/bin/python backend/property-service/experiments/search_strategies.py \\
        [--concurrency 1 10 50] [--requests 400]

Same dataset (the seeded pool) and the same workload for every strategy: a fixed list of 24 search
bodies (12 with a `q` keyword, 12 filter-only), sent round-robin through POST /properties/search with
only `search_strategy` changed. For each strategy x concurrency level it records avg/p50/p95/p99
latency, throughput, error rate, X-Cache mix, CPU and memory of the MySQL and Redis containers
(docker stats), Redis used_memory and the API process RSS. Before each `cached` level search_epoch is
incremented so the cache starts cold (warm-up is part of the measurement).
Writes results/search_strategies.csv, search_strategies_raw.csv, search_strategies_*.png, search_strategies_run.json.
"""
import argparse

from common import (require_rate_limit_room, PALETTE, DockerSampler, add_bench_rows, api_rss_mb, header, plt, print_table, redis_client,
                    remove_bench_rows, run_load, save_context, summarize, write_csv)

CITIES = ["San Jose", "Sunnyvale", "Cupertino", "Santa Clara", "Mountain View", "Palo Alto"]
KEYWORDS = ["hot tub", "downtown", "quiet", "family", "studio", "workspace"]
WORKLOAD: list[dict] = []
for i, city in enumerate(CITIES):
    WORKLOAD.append({"location": city, "guests": 2 + i % 3, "price_max": "300.00", "sort": "relevance"})
    WORKLOAD.append({"location": city, "amenities": ["wifi", "parking"], "property_types": ["apartment", "condo", "house"],
                     "sort": "price_asc"})
    WORKLOAD.append({"location": city, "q": KEYWORDS[i], "sort": "relevance"})
    WORKLOAD.append({"q": KEYWORDS[(i + 3) % 6], "min_rating": 4.0, "sort": "rating"})
STRATEGIES = ("indexed", "fulltext", "cached")


def one_level(strategy: str, concurrency: int, total: int) -> tuple[dict, list[dict]]:
    r = redis_client()
    if strategy == "cached":
        r.incr("search_epoch")                      # cold start for this level
    mem_before = r.info("memory")["used_memory"]

    def req(c, i):
        body = {**WORKLOAD[i % len(WORKLOAD)], "search_strategy": strategy, "page_size": 20}
        res = c.post("/api/v1/properties/search", json=body)
        ok = res.status_code == 200
        return {"ok": ok, "status": res.status_code, "x_cache": res.headers.get("x-cache"),
                "has_q": "q" in body, "total": res.json()["data"]["total"] if ok else None}

    with DockerSampler() as sampler:
        rows, wall = run_load(req, total, concurrency)
    ms = [x["latency_ms"] for x in rows]
    errors = sum(1 for x in rows if not x["ok"])
    hits = sum(1 for x in rows if x["x_cache"] == "HIT")
    summary = {
        "strategy": strategy, "concurrency": concurrency, **summarize(ms),
        "throughput_rps": round(total / wall, 1), "error_rate_pct": round(100 * errors / total, 2),
        "cache_hit_pct": round(100 * hits / total, 1),
        "q_p50_ms": summarize([x["latency_ms"] for x in rows if x["has_q"]])["p50_ms"],
        "filter_p50_ms": summarize([x["latency_ms"] for x in rows if not x["has_q"]])["p50_ms"],
        **sampler.summary(),
        "redis_used_memory_delta_kb": round((r.info("memory")["used_memory"] - mem_before) / 1024, 1),
        "api_rss_mb": api_rss_mb(),
    }
    for x in rows:
        x.update(strategy=strategy, concurrency=concurrency)
    return summary, rows


def check_same_results() -> list[dict]:
    """Same filters -> same totals for indexed and cached; fulltext differs only where q is present."""
    from common import client
    out = []
    with client() as c:
        for body in WORKLOAD[:8]:
            totals = {s: c.post("/api/v1/properties/search", json={**body, "search_strategy": s}).json()["data"]["total"]
                      for s in STRATEGIES}
            out.append({"query": str({k: v for k, v in body.items() if k != "sort"}), **totals})
    return out


def charts(summary: list[dict], prefix):
    pyplot = plt()
    levels = sorted({s["concurrency"] for s in summary})
    fig, axes = pyplot.subplots(1, 3, figsize=(14, 4.2))
    for strat in STRATEGIES:
        rows = [s for s in summary if s["strategy"] == strat]
        axes[0].plot(levels, [s["p50_ms"] for s in rows], marker="o", color=PALETTE[strat], label=f"{strat} p50")
        axes[0].plot(levels, [s["p95_ms"] for s in rows], marker="o", ls="--", color=PALETTE[strat], label=f"{strat} p95")
        axes[1].plot(levels, [s["throughput_rps"] for s in rows], marker="o", color=PALETTE[strat], label=strat)
        axes[2].plot(levels, [s.get("mysql_cpu_avg_pct", 0) for s in rows], marker="o", color=PALETTE[strat], label=strat)
    for ax, title, ylab in ((axes[0], "Latency", "ms"), (axes[1], "Throughput", "requests / s"),
                            (axes[2], "MySQL container CPU (avg)", "% of one core")):
        ax.set_xscale("log")
        ax.set_xticks(levels)
        ax.set_xticklabels(levels)
        ax.set_xlabel("concurrent clients")
        ax.set_title(title)
        ax.set_ylabel(ylab)
        ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(f"{prefix}_latency_throughput.png")

    fig, ax = pyplot.subplots(figsize=(7, 4))
    width = 0.27
    for k, strat in enumerate(STRATEGIES):
        rows = [s for s in summary if s["strategy"] == strat]
        ax.bar([i + (k - 1) * width for i in range(len(levels))], [s["q_p50_ms"] for s in rows], width,
               color=PALETTE[strat], label=f"{strat}")
    ax.set_xticks(range(len(levels)))
    ax.set_xticklabels([f"c={c}" for c in levels])
    ax.set_ylabel("p50 latency of keyword (q) queries, ms")
    ax.set_title("Keyword queries: LIKE (indexed/cached) vs MATCH ... AGAINST (fulltext)")
    ax.legend()
    fig.tight_layout()
    fig.savefig(f"{prefix}_keyword_p50.png")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 10, 50])
    ap.add_argument("--requests", type=int, default=400, help="requests per strategy and level")
    ap.add_argument("--scale", type=int, default=0,
                    help="add N synthetic active listings for the run (removed afterwards)")
    args = ap.parse_args()
    require_rate_limit_room(3 * len(args.concurrency) * args.requests + 30)
    try:
        added = add_bench_rows(args.scale)
        if added:
            print(f"added {added} synthetic listings (host 9999) for this run")
        run(args)
    finally:
        if args.scale:
            print(f"removed {remove_bench_rows()} synthetic listings")


def run(args):
    tag = f"_scale{args.scale}" if args.scale else ""
    ctx = header("Search strategy comparison (spec 13.8)")
    print(f"workload: {len(WORKLOAD)} bodies round-robin, {args.requests} requests per strategy per level\n")

    same = check_same_results()
    print("Result totals per strategy for the first 8 workload bodies (indexed and cached must match):")
    print_table(same, ["query", *STRATEGIES])

    summary, raw = [], []
    for c in args.concurrency:
        for strat in STRATEGIES:
            s, rows = one_level(strat, c, args.requests)
            summary.append(s)
            raw.extend(rows)
            print(f"  done {strat:8} c={c:<3} p50={s['p50_ms']} ms  {s['throughput_rps']} req/s  errors={s['error_rate_pct']}%")
    write_csv(f"search_strategies{tag}", summary)
    write_csv(f"search_strategies{tag}_raw", raw)
    print()
    print_table(summary, ["strategy", "concurrency", "avg_ms", "p50_ms", "p95_ms", "p99_ms", "throughput_rps",
                          "error_rate_pct", "cache_hit_pct", "q_p50_ms", "filter_p50_ms"])
    print()
    print_table(summary, ["strategy", "concurrency", "mysql_cpu_avg_pct", "mysql_cpu_max_pct", "mysql_mem_max_mb",
                          "redis_cpu_avg_pct", "redis_mem_max_mb", "redis_used_memory_delta_kb", "api_rss_mb"])
    from common import RESULTS
    charts(summary, str(RESULTS / f"search_strategies{tag}"))
    save_context(f"search_strategies{tag}", ctx, {"workload": WORKLOAD, "same_results": same, "summary": summary})
    print(f"\nWrote results/search_strategies{tag}.csv, _raw.csv, _latency_throughput.png, _keyword_p50.png, _run.json")


if __name__ == "__main__":
    main()
