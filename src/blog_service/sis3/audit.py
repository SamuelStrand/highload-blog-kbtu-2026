"""Recompute the reported percentiles and throughput from the files of a completed run."""

import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median, quantiles

from blog_service.sis3.benchmark import EXPERIMENTS, trace, trace_hash


def check(condition, message):
    if not condition:
        raise ValueError(message)


def table(path):
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def matching(value, expected):
    return (
        value in (None, "")
        if expected is None
        else math.isclose(float(value), expected, rel_tol=1e-9, abs_tol=1e-9)
    )


def audit(directory: Path):
    meta = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    config = meta["config"]
    check(meta["status"] == "completed", "Run did not finish")
    totals = Counter()
    hashes = {}
    fixture = json.loads((directory / "dataset.json").read_text(encoding="utf-8"))
    summary_rows = {
        (r["experiment"], r["side"], r["operation"]): r for r in table(directory / "summary.csv")
    }
    saved_trials = {(r["trial"], r["operation"]): r for r in table(directory / "trials.csv")}
    paired_rows = {
        (r["experiment"], r["operation"], int(r["repeat"])): r
        for r in table(directory / "paired.csv")
    }
    values = {}
    for exp in EXPERIMENTS:
        for rep in range(1, config["repeats"] + 1):
            pair = []
            for side in ("before", "after"):
                name = f"{exp.name}-{rep}-{side}"
                trial = json.loads(
                    (directory / "trials" / (name + ".json")).read_text(encoding="utf-8")
                )
                check(
                    (trial["variant"], trial["pool_mode"]) == getattr(exp, side),
                    name + " configuration",
                )
                pair.append(trial["trace_sha256"])
                path = directory / "observations" / (name + ".csv")
                rows = table(path)
                n = exp.requests if config["profile"] == "full" else 40
                inputs = trace(exp, n, fixture, trial["seed"], "m")
                check(trace_hash(inputs) == trial["trace_sha256"], name + " input fingerprint")
                check(
                    [r["operation"] for r in rows] == [r[0] for r in inputs],
                    name + " request order",
                )
                check(
                    len(rows) == n and [int(r["index"]) for r in rows] == list(range(n)),
                    name + " request indexes",
                )
                check(all(float(r["latency_ms"]) >= 0 for r in rows), name + " timing")
                check(
                    all(r["http_version"] == "HTTP/2" for r in rows if int(r["status"])),
                    name + " negotiated versions",
                )
                check(
                    all(
                        bool(r["error"])
                        == (int(r["status"]) != (201 if r["operation"] == "create_post" else 200))
                        for r in rows
                    ),
                    name + " error classification",
                )
                weights = sum(exp.weights.values())
                check(
                    Counter(r["operation"] for r in rows)
                    == {k: v * n // weights for k, v in exp.weights.items()},
                    name + " workload mix",
                )
                check(
                    trial["lag_samples"] and all(p["busy"] == 0 for p in trial["pools"].values()),
                    name + " telemetry",
                )
                check(
                    trial["end"]["replication"].get("state") == "streaming", name + " standby state"
                )
                hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
                for op in ("all", *exp.weights):
                    row = saved_trials[name, op]
                    sample = [r for r in rows if op == "all" or r["operation"] == op]
                    successes = [float(r["latency_ms"]) for r in sample if not r["error"]]
                    q = (
                        quantiles(successes, n=100, method="inclusive")
                        if len(successes) > 1
                        else (successes or [None]) * 99
                    )
                    errors = len(sample) - len(successes)
                    measures = {
                        "p95_ms": q[94],
                        "p99_ms": q[98],
                        "success_rps": len(successes) / float(row["duration_s"]),
                        "errors": errors,
                        "requests": len(sample),
                        "error_rate": errors / len(sample),
                    }
                    for k, value in measures.items():
                        check(matching(row[k], value), f"{name}/{op}/{k} differs from raw CSV")
                    values.setdefault((exp.name, side, op), []).append(measures)
                    if op == "all":
                        totals.update({"requests": len(sample), "errors": errors})
            check(pair[0] == pair[1], f"{exp.name}-{rep} trace differs")
            for op in ("all", *exp.weights):
                before = values[exp.name, "before", op][-1]
                after = values[exp.name, "after", op][-1]
                paired = paired_rows[exp.name, op, rep]
                for metric, column, sign in (
                    ("p95_ms", "p95_reduction_pct", -1),
                    ("p99_ms", "p99_reduction_pct", -1),
                    ("success_rps", "rps_change_pct", 1),
                ):
                    a, b = before[metric], after[metric]
                    expected = sign * (b - a) / a * 100 if a and b is not None else None
                    check(matching(paired[column], expected), f"{exp.name}/{rep}/{op}/{column}")
    check(
        totals["requests"] == meta["measured_requests"] and totals["errors"] == meta["errors"],
        "Metadata totals",
    )
    check(
        len(hashes) == len(meta["trials_order"]) and len(values) == len(summary_rows),
        "Incomplete summary",
    )
    for group, samples in values.items():
        row = summary_rows[group]
        for key in ("requests", "errors"):
            check(int(row[key]) == sum(r[key] for r in samples), f"{group} {key}")
        for key in ("p95_ms", "p99_ms", "success_rps", "error_rate"):
            observed = [r[key] for r in samples if r[key] is not None]
            for suffix, func in (("median", median), ("min", min), ("max", max)):
                check(
                    matching(row[f"{key}_{suffix}"], func(observed) if observed else None),
                    f"{group} {key} {suffix}",
                )
    return {"status": "passed", "trials": len(hashes), **dict(totals), "observation_sha256": hashes}
