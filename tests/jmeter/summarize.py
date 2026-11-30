"""Turn JMeter CSV results into percentile rows and a small SVG chart."""
from __future__ import annotations

import csv
import json
import math
import sys
from pathlib import Path


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct / 100
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def load_jtl(path: Path) -> list[dict]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def summarize(path: Path) -> dict:
    rows = load_jtl(path)
    elapsed = [float(row["elapsed"]) for row in rows if row.get("elapsed")]
    ok = sum(1 for row in rows if row.get("success", "").lower() == "true")
    stamps = [int(float(row["timeStamp"])) for row in rows if row.get("timeStamp")]
    duration_s = (max(stamps) - min(stamps)) / 1000 if len(stamps) > 1 else 0
    return {
        "file": path.name,
        "samples": len(rows),
        "success": ok,
        "errors": len(rows) - ok,
        "duration_s": round(duration_s, 3),
        "throughput_per_s": round(len(rows) / duration_s, 2) if duration_s else None,
        "p50_ms": round(percentile(elapsed, 50), 1),
        "p95_ms": round(percentile(elapsed, 95), 1),
        "p99_ms": round(percentile(elapsed, 99), 1),
    }


def chart(series: list[dict], title: str, out: Path) -> None:
    """Grouped bars of p50, p95, p99. series items need a 'label' and the three percentiles."""
    width, height = 640, 320
    left, right, top, bottom = 56, 16, 36, 48
    plot_w = width - left - right
    plot_h = height - top - bottom
    keys = ("p50_ms", "p95_ms", "p99_ms")
    colors = ("#5b8def", "#e07a3d", "#c23b4e")
    peak = max((item[key] for item in series for key in keys), default=1) or 1
    group_w = plot_w / max(len(series), 1)
    bar_w = group_w / 4
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#161616"/>',
        f'<text x="{left}" y="22" fill="#eee" font-family="system-ui,sans-serif" font-size="14">{title}</text>',
    ]
    for tick in (0, 0.5, 1):
        y = top + plot_h - tick * plot_h
        label = int(round(peak * tick))
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#333"/>')
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" fill="#aaa" font-size="11" text-anchor="end">{label}</text>')
    for index, item in enumerate(series):
        origin = left + index * group_w + bar_w * 0.5
        for bar, key in enumerate(keys):
            value = item[key]
            h = 0 if peak == 0 else (value / peak) * plot_h
            x = origin + bar * bar_w
            y = top + plot_h - h
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w - 4:.1f}" height="{h:.1f}" fill="{colors[bar]}"/>')
        parts.append(
            f'<text x="{origin + bar_w:.1f}" y="{height - 18}" fill="#ccc" font-size="12" text-anchor="middle">{item["label"]}</text>'
        )
    legend = [("p50", colors[0]), ("p95", colors[1]), ("p99", colors[2])]
    for index, (name, color) in enumerate(legend):
        x = left + index * 70
        parts.append(f'<rect x="{x}" y="{height - 12}" width="10" height="10" fill="{color}"/>')
        parts.append(f'<text x="{x + 14}" y="{height - 3}" fill="#ccc" font-size="11">{name}</text>')
    parts.append("</svg>")
    out.write_text("\n".join(parts))


def main(argv: list[str]) -> None:
    if len(argv) < 3:
        raise SystemExit("usage: summarize.py <out.json> <label=file.jtl> ...")
    out = Path(argv[1])
    rows = []
    for item in argv[2:]:
        label, raw = item.split("=", 1)
        summary = summarize(Path(raw))
        summary["label"] = label
        rows.append(summary)
    out.write_text(json.dumps(rows, indent=2) + "\n")
    chart(rows, out.stem.replace("-", " "), out.with_suffix(".svg"))
    for row in rows:
        print(
            f"{row['label']}: n={row['samples']} ok={row['success']} err={row['errors']} "
            f"p50={row['p50_ms']} p95={row['p95_ms']} p99={row['p99_ms']} tput={row['throughput_per_s']}/s"
        )


if __name__ == "__main__":
    main(sys.argv)
