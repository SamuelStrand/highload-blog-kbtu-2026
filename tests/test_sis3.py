"""Invariants of the paired database-tuning experiment."""

from collections import Counter
from unittest.mock import MagicMock

import pytest

from blog_service.sis3.benchmark import EXPERIMENTS, summarize, trace, trace_hash
from blog_service.sis3.results import improvement


async def test_busy_lab_preserves_an_in_progress_run_on_resume(tmp_path, monkeypatch):
    from blog_service.sis3 import benchmark

    marker = tmp_path / "metadata.json"
    marker.write_text('{"status":"running"}', encoding="utf-8")

    busy = MagicMock()
    busy.return_value.__aenter__.side_effect = RuntimeError("already in use")
    monkeypatch.setattr(benchmark, "exclusive", busy)
    with pytest.raises(RuntimeError, match="already in use"):
        await benchmark.run(None, tmp_path, "smoke", resume=True)
    assert marker.read_text(encoding="utf-8") == '{"status":"running"}'


def test_mixed_pair_replays_same_inputs_with_distinct_writes():
    target = [{"id": str(i), "cursor": f"position-{i}"} for i in range(20)]
    fixture = {"posts": 100000, "feeds": target, "threads": target}
    exp = EXPERIMENTS[-1]
    rows = trace(exp, 1000, fixture, 200000, "m")
    assert Counter(row[0] for row in rows) == {
        "get_post": 300,
        "list_posts": 300,
        "list_comments": 300,
        "create_post": 100,
    }
    assert trace_hash(rows) == trace_hash(trace(exp, 1000, fixture, 200000, "m"))
    assert trace_hash(rows) != trace_hash(trace(exp, 1000, fixture, 200001, "m"))
    assert len({key for *_, key in rows if key}) == 100
    paths = {row[2] for row in rows}
    assert len([p for p in paths if "cursor=" in p]) > 10
    assert len([p for p in paths if p.startswith("/v1/posts/") and "?" not in p]) > 200


def test_error_counts_and_operation_share_use_whole_batch_duration():
    rows = [
        {"operation": "get_post", "error": "", "latency_ms": 10},
        {"operation": "get_post", "error": "http_503", "latency_ms": 900},
        {"operation": "create_post", "error": "", "latency_ms": 20},
    ]
    metrics = {r["operation"]: r for r in summarize(rows, 2)}
    assert metrics["all"]["p95_ms"] == 19.5
    assert metrics["all"]["success_rps"] == 1
    assert metrics["get_post"]["success_rps"] == 0.5
    assert metrics["get_post"]["p99_ms"] == 10
    assert metrics["get_post"]["errors"] == 1
    assert improvement(20, 30) == -50
