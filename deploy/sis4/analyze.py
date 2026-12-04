"""Recompute peak metrics from raw k6 samples, summarize pod counters and plot measured runs."""

import argparse
import csv
import gzip
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def percentile(values, q):
    pos = (len(values) - 1) * q
    i = int(pos)
    return values[i] + (pos - i) * (values[min(i + 1, len(values) - 1)] - values[i])


def counters(samples):
    previous = dict(samples[0]["pod_metrics"])
    total = Counter()
    for sample in samples[1:]:
        for pod, values in sample["pod_metrics"].items():
            for key in (
                "hits",
                "misses",
                "reads",
                "source_reads",
                "db_selects",
                "fallback_rejected",
            ):
                before = previous.get(pod, {}).get(key, 0)
                after = values.get(key, 0)
                total[key] += after - before if after >= before else after
            previous[pod] = values
    return total


def analyze(directory):
    profile = json.loads((directory / "environment.json").read_text())["profile"]
    with (directory / "summary.csv").open() as f:
        trials = list(csv.DictReader(f))
    groups = {}
    table = [
        "| Trial | Offered RPS | Success RPS | p95 ms | p99 ms | Errors | Peak dropped | Source reads¹ | Hit ratio¹ | Max serving pods |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    fig, axes = plt.subplots(2, 1, figsize=(9, 7), layout="constrained")
    for t in trials:
        name = t["trial"]
        with gzip.open(directory / (name + ".csv.gz"), "rt") as raw:
            times = []
            success = errors = drops = 0
            for r in csv.DictReader(raw):
                if r["scenario"] != "peak":
                    continue
                metric = r["metric_name"]
                value = float(r["metric_value"])
                if metric == "success_latency":
                    times.append(value)
                elif metric == "failed":
                    errors += int(value)
                elif metric == "successful":
                    success += int(value)
                elif metric == "dropped_iterations":
                    drops += int(value)
        if not times or len(times) != success or errors != int(t["errors"]):
            raise ValueError(f"Inconsistent raw request counts for {name}")
        duration = 30 if name.startswith("cal-") else (12 if profile == "smoke" else 100)
        if not math.isclose(success / duration, float(t["success_rps"])):
            raise ValueError(f"Throughput mismatch for {name}")
        times.sort()
        for label, fraction in (("p95_ms", 0.95), ("p99_ms", 0.99)):
            if not math.isclose(float(t[label]), percentile(times, fraction), abs_tol=0.01):
                raise ValueError(f"Percentile mismatch: {name}/{label}")
        samples = json.loads((directory / (name + "-timeline.json")).read_text())
        counts = counters(samples)
        hits = counts["hits"] / max(1, counts["reads"])
        if not name.startswith("cal-"):
            groups.setdefault(name[0], []).append(t)
            table.append(
                f"| {name} | {t['offered_rps']} | {float(t['success_rps']):.1f} | "
                f"{float(t['p95_ms']):.1f} | {float(t['p99_ms']):.1f} | {errors} | "
                f"{drops} | {counts['source_reads']} | {hits:.1%} | {t['max_ready_api']} |"
            )
        if name.startswith("C-"):
            axes[1].step(
                [s["seconds"] for s in samples],
                [len(s["pod_metrics"]) for s in samples],
                where="post",
                label=name,
            )
    aggregates = ["| Mode | Repetitions | Median success RPS | Median p95 (ms) | Median p99 (ms) |",
                  "|---|---:|---:|---:|---:|"]
    for mode, rows in groups.items():
        medians = [median(float(r[field]) for r in rows) for field in ("success_rps", "p95_ms", "p99_ms")]
        aggregates.append(f"| {mode} | {len(rows)} | " + " | ".join(f"{v:.2f}" for v in medians) + " |")
        axes[0].bar(mode, median(float(r["p99_ms"]) for r in rows), color="#284d72")
    axes[0].set_ylabel("Median peak p99 (ms)")
    axes[1].set(xlabel="Elapsed seconds since trial start", ylabel="Reachable API pods")
    if "C" in groups:
        axes[1].legend()
    fig.savefig(directory / "latency-and-scaling.png", dpi=145)
    plt.close(fig)
    (directory / "SUMMARY.md").write_text(
        "# Load measurements\n\n"
        + "\n".join(aggregates) + "\n\n" + "\n".join(table)
        + "\n\n¹ Sampled counter differences include warm-up and cooldown. Latency and successful RPS cover peak only.\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    analyze(parser.parse_args().directory)
