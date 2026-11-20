"""Summaries of independent trials and paired latency changes."""

import os
from collections import defaultdict
from statistics import median

from blog_service.sis3.benchmark import EXPERIMENTS, csv_rows


def improvement(before, after):
    return (before - after) * 100 / before if before and after is not None else None


def aggregate(output, trials):
    records = [
        {
            **{
                k: run[k] for k in ("trial", "experiment", "side", "repeat", "variant", "pool_mode")
            },
            **row,
        }
        for run in trials
        for row in run["metrics"]
    ]
    csv_rows(output / "trials.csv", records)
    groups = defaultdict(list)
    for r in records:
        groups[r["experiment"], r["side"], r["operation"]].append(r)
    summary, pairs = [], []
    for (case, side, op), rows in groups.items():
        row = {
            "experiment": case,
            "side": side,
            "operation": op,
            "repeats": len(rows),
            "requests": sum(r["requests"] for r in rows),
            "errors": sum(r["errors"] for r in rows),
        }
        for field in ("p95_ms", "p99_ms", "success_rps", "error_rate", "duration_s"):
            values = [r[field] for r in rows if r[field] is not None]
            for suffix, func in (("median", median), ("min", min), ("max", max)):
                row[f"{field}_{suffix}"] = func(values) if values else None
        summary.append(row)
        if side == "before":
            for a, b in zip(rows, groups[case, "after", op], strict=True):
                if a["repeat"] != b["repeat"]:
                    raise ValueError("Mismatched trial pair")
                pairs.append(
                    {
                        "experiment": case,
                        "operation": op,
                        "repeat": a["repeat"],
                        "p95_reduction_pct": improvement(a["p95_ms"], b["p95_ms"]),
                        "p99_reduction_pct": improvement(a["p99_ms"], b["p99_ms"]),
                        "rps_change_pct": improvement(a["success_rps"], b["success_rps"]) * -1
                        if a["success_rps"]
                        else None,
                    }
                )
    csv_rows(output / "summary.csv", summary)
    csv_rows(output / "paired.csv", pairs)

    def number(value):
        return "n/a" if value is None else f"{value:.2f}"

    lines = [
        "# Database workload measurements",
        "",
        "Each latency and throughput value is the median of the per-trial statistic. Latency uses successful responses. The RPS of an operation in a mixture is its successes divided by the duration of the whole batch.",
        "",
        "| Experiment | Side | Operation | p95 ms | p99 ms | Successful RPS | Errors / requests |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for row in summary:
        lines.append(
            f"| {row['experiment']} | {row['side']} | {row['operation']} | "
            f"{number(row['p95_ms_median'])} | {number(row['p99_ms_median'])} | "
            f"{number(row['success_rps_median'])} | {row['errors']} / {row['requests']} |"
        )
    (output / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    os.environ.setdefault("MPLCONFIGDIR", str(output.resolve() / ".matplotlib-cache"))
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    overview = {(r["experiment"], r["side"]): r for r in summary if r["operation"] == "all"}
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.6), layout="constrained")
    for ax, metric in zip(axes, ("p95", "p99"), strict=True):
        for side, offset, color in (("before", -0.18, "#65758a"), ("after", 0.18, "#087f77")):
            values = [overview[e.name, side][metric + "_ms_median"] for e in EXPERIMENTS]
            ax.bar(
                [i + offset for i in range(len(values))],
                [v if v is not None else float("nan") for v in values],
                width=0.36,
                label=side,
                color=color,
            )
        ax.set_xticks(range(len(EXPERIMENTS)), [e.name for e in EXPERIMENTS], rotation=15)
        ax.set_ylabel(f"{metric} latency (ms, log scale)")
        ax.set_yscale("log")
        ax.grid(axis="y", alpha=0.2)
        ax.legend()
    fig.savefig(output / "latency.png", dpi=140)
    plt.close(fig)
