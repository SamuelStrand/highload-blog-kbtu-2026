"""Paired HTTP/2 database-tuning experiments with one fixed trace per pair."""

import asyncio
import csv
import hashlib
import json
import platform
import random
import ssl
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import httpx
import psutil

from blog_service.benchmark import percentile
from blog_service.sis3.cluster import connection, status, wait_replay
from blog_service.sis3.dataset import DATASET_VERSION, counts, exclusive, prepare_dataset, seed_id
from blog_service.sis3.evidence import capture_plans, verify_live, write_json
from blog_service.sis3.runtime import trial_server
from blog_service.users.auth import issue_token


@dataclass(frozen=True)
class Experiment:
    name: str
    before: tuple[str, str]
    after: tuple[str, str]
    weights: dict[str, int]
    requests: int


MIX = {"get_post": 3, "list_posts": 3, "list_comments": 3, "create_post": 1}
EXPERIMENTS = (
    Experiment(
        "indexes",
        ("noindex", "pooled"),
        ("flat", "pooled"),
        {"list_posts": 1, "list_comments": 1},
        4000,
    ),
    Experiment(
        "partitions",
        ("flat", "pooled"),
        ("hash8", "pooled"),
        {"get_post": 1, "list_posts": 1},
        4000,
    ),
    Experiment("pooling", ("flat", "null"), ("flat", "pooled"), {"get_post": 1}, 2000),
    Experiment("replica", ("hash8", "split_primary"), ("hash8", "split_replica"), MIX, 10000),
    Experiment("overall", ("flat", "pooled"), ("hash8", "split_replica"), MIX, 10000),
)


def trace(exp, n, fixture, seed, phase):
    weight = sum(exp.weights.values())
    if n % weight:
        raise ValueError("Trace size must be divisible by operation weight")
    rng = random.Random(seed)
    operations = [op for op, units in exp.weights.items() for _ in range(units * n // weight)]
    rng.shuffle(operations)
    rows = []
    for i, op in enumerate(operations):
        method, key, body = "GET", "", b""
        if op == "get_post":
            path = "/v1/posts/" + str(seed_id("post", rng.randrange(fixture["posts"])))
        elif op in ("list_posts", "list_comments"):
            choices = fixture["feeds" if op == "list_posts" else "threads"]
            hot_count = 2 if op == "list_posts" else 4
            target = rng.choice(choices[:hot_count] if rng.random() < 0.6 else choices[hot_count:])
            path = (
                f"/v1/authors/{target['id']}/posts"
                if op == "list_posts"
                else f"/v1/posts/{target['id']}/comments"
            ) + "?limit=20"
            if target["cursor"] and rng.random() < 0.5:
                path += "&cursor=" + target["cursor"]
        else:
            path, method = "/v1/posts", "POST"
            key = f"sis3-{seed:08x}-{phase}-{i:06d}"
            body = json.dumps(
                {"title": f"Measured post {i:06d}", "body": "x" * 512}, separators=(",", ":")
            ).encode()
        rows.append((op, method, path, body, key))
    return rows


def trace_hash(trace_rows):
    digest = hashlib.sha256()
    for op, method, path, body, key in trace_rows:
        digest.update(
            b"\0".join([op.encode(), method.encode(), path.encode(), body, key.encode()]) + b"\n"
        )
    return digest.hexdigest()


def csv_rows(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=records[0])
        writer.writeheader()
        writer.writerows(records)


async def measure(client, trace_rows, token, concurrency):
    observations = [None] * len(trace_rows)
    pending = iter(enumerate(trace_rows))

    async def worker():
        for i, (op, method, path, body, key) in pending:
            headers = {"Accept-Encoding": "identity"}
            if key:
                headers.update(
                    {
                        "Authorization": f"Bearer {token}",
                        "Idempotency-Key": key,
                        "Content-Type": "application/json",
                    }
                )
            req = client.build_request(method, path, content=body, headers=headers)
            error = protocol = ""
            code = size = 0
            start = time.perf_counter_ns()
            try:
                response = await client.send(req)
            except httpx.HTTPError as exc:
                error = type(exc).__name__
            elapsed = (time.perf_counter_ns() - start) / 1e6
            if not error:
                protocol, code, size = (
                    response.http_version,
                    response.status_code,
                    len(response.content),
                )
                if protocol != "HTTP/2":
                    raise RuntimeError(f"Expected HTTP/2, got {protocol}")
                if code != (201 if key else 200):
                    error = f"http_{code}"
            observations[i] = {
                "index": i,
                "operation": op,
                "status": code,
                "error": error,
                "latency_ms": elapsed,
                "http_version": protocol,
                "body_bytes": size,
            }

    start = time.perf_counter()
    async with asyncio.TaskGroup() as group:
        for _ in range(concurrency):
            group.create_task(worker())
    return observations, time.perf_counter() - start


def summarize(rows, duration):
    output = []
    for op in ["all", *sorted({row["operation"] for row in rows})]:
        group = rows if op == "all" else [row for row in rows if row["operation"] == op]
        latencies = [row["latency_ms"] for row in group if not row["error"]]
        errors = len(group) - len(latencies)
        output.append(
            {
                "operation": op,
                "requests": len(group),
                "successes": len(latencies),
                "errors": errors,
                "error_rate": errors / len(group),
                "duration_s": duration,
                "success_rps": len(latencies) / duration,
                "p95_ms": percentile(latencies, 95),
                "p99_ms": percentile(latencies, 99),
            }
        )
    return output


async def sample_lag(conn, stop, samples):
    start = time.perf_counter()
    while True:
        row = await conn.fetchrow(
            "SELECT state, pg_wal_lsn_diff(pg_current_wal_flush_lsn(), replay_lsn)::bigint AS bytes "
            "FROM pg_stat_replication WHERE application_name='sis3_standby'"
        )
        if not row or row["state"] != "streaming":
            raise RuntimeError("Replication disconnected during measurement")
        samples.append(
            {"elapsed_s": round(time.perf_counter() - start, 3), "reported_lag_bytes": row["bytes"]}
        )
        if stop.is_set():
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass


async def run_trial(lab, output, exp, side, rep, smoke):
    variant, mode = getattr(exp, side)
    concurrency, warmup = (4, 10) if smoke else (20, 200)
    volume = 40 if smoke else exp.requests
    fixture = await prepare_dataset(lab, variant, smoke)
    seed = 200_000 + EXPERIMENTS.index(exp) * 1000 + rep
    warm = trace(exp, warmup, fixture, seed + 300_000, "w")
    rows = trace(exp, volume, fixture, seed, "m")
    settings = lab.app_settings()
    token = issue_token(fixture["writer"], settings)
    tls = ssl.create_default_context(cafile=str(settings.ca_file))
    async with (
        trial_server(lab, mode) as (base, metrics),
        httpx.AsyncClient(
            base_url=base,
            http2=True,
            verify=tls,
            trust_env=False,
            timeout=httpx.Timeout(30),
            limits=httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency),
        ) as client,
    ):
        warm_rows, _ = await measure(client, warm, token, concurrency)
        warm_errors = dict(Counter(r["error"] for r in warm_rows if r["error"]))
        if len(warm_rows) == sum(warm_errors.values()):
            raise RuntimeError("All warm-up requests failed: " + str(warm_errors))
        start_lsn = await wait_replay(lab)
        samples, stop = [], asyncio.Event()
        metrics.reset()
        async with connection(lab, database="postgres") as monitor, asyncio.TaskGroup() as tasks:
            tasks.create_task(sample_lag(monitor, stop, samples))
            try:
                obs, duration = await measure(client, rows, token, concurrency)
            finally:
                stop.set()
        pools = metrics.snapshot()
    if any(p["busy"] for p in pools.values()):
        raise RuntimeError("Application retained a checked-out connection after the batch")
    final_state = await status(lab)
    trial_id = f"{exp.name}-{rep}-{side}"
    observation_path = f"observations/{trial_id}.csv"
    csv_rows(output / observation_path, obs)
    result = {
        "trial": trial_id,
        "experiment": exp.name,
        "side": side,
        "repeat": rep,
        "variant": variant,
        "pool_mode": mode,
        "concurrency": concurrency,
        "warmup": warmup,
        "warmup_errors": warm_errors,
        "trace_sha256": trace_hash(rows),
        "seed": seed,
        "observations": observation_path,
        "pools": pools,
        "start_lsn": start_lsn,
        "end": final_state,
        "lag_samples": samples,
        "metrics": summarize(obs, duration),
    }
    write_json(output / "trials" / f"{trial_id}.json", result)
    return result


async def run(lab, output, profile, resume=False):
    async with exclusive(lab):
        return await _run_locked(lab, output, profile, resume)


async def _run_locked(lab, output, profile, resume):
    from blog_service.sis3.audit import audit
    from blog_service.sis3.results import aggregate

    smoke = profile == "smoke"
    output = Path(output)
    if not resume:
        output.mkdir(parents=True, exist_ok=False)
    meta_path = output / "metadata.json"
    config = {
        "profile": profile,
        "experiments": [asdict(e) for e in EXPERIMENTS],
        "dataset_version": DATASET_VERSION,
        "users_posts_comments": counts(smoke),
        "concurrency": 4 if smoke else 20,
        "warmup": 10 if smoke else 200,
        "repeats": 1 if smoke else 3,
        "http": "HTTP/2",
        "http_timeout_s": 30,
        "http_retries": 0,
        "db_statement_timeout_ms": 3000,
        "db_pool_timeout_s": 1,
        "db_lock_timeout_ms": 1000,
        "read_split": [4, 16],
        "single_pool_size": 20,
        "trace_seed_base": 200000,
        "api_workers": 1,
        "client_and_api_share_event_loop": True,
    }
    config = json.loads(json.dumps(config))
    if resume:
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        if metadata["config"] != config or metadata["status"] == "completed":
            raise ValueError("Cannot resume this configuration or a completed run")
    else:
        async with connection(lab, database="postgres") as conn:
            pg = await conn.fetchval("SELECT version()")
        metadata = {
            "started_at": datetime.now(UTC).isoformat(),
            "config": config,
            "postgresql": pg,
            "OS": platform.platform(),
            "CPU": platform.processor(),
            "cpu_cores": psutil.cpu_count(logical=False),
            "logical_cpus": psutil.cpu_count(),
            "ram_bytes": psutil.virtual_memory().total,
            "python": sys.version,
            "packages": {
                p: version(p)
                for p in ("asyncpg", "sqlalchemy", "fastapi", "hypercorn", "httpx", "h2")
            },
            "trials_order": [],
            "status": "running",
        }
    metadata["status"] = "running"
    metadata.pop("error", None)
    write_json(meta_path, metadata)
    results = []
    try:
        if not all(
            (output / filename).is_file() for filename in ("verification.json", "dataset.json")
        ):
            await capture_plans(lab, output / "plans", smoke)
            fixture = await prepare_dataset(lab, "hash8", smoke)
            write_json(output / "dataset.json", fixture)
            write_json(output / "verification.json", await verify_live(lab, fixture))
        for exp in EXPERIMENTS:
            for rep in range(1, config["repeats"] + 1):
                pair = []
                for side in ("before", "after") if rep % 2 else ("after", "before"):
                    label = f"{exp.name}-{rep}-{side}"
                    existing = output / "trials" / f"{label}.json"
                    if resume and existing.is_file():
                        trial = json.loads(existing.read_text(encoding="utf-8"))
                        if not (output / trial["observations"]).is_file():
                            raise RuntimeError(f"Incomplete observations for {label}")
                    else:
                        print(f"Starting {label}", flush=True)
                        trial = await run_trial(lab, output, exp, side, rep, smoke)
                    results.append(trial)
                    pair.append(trial["trace_sha256"])
                    metadata["trials_order"] = [r["trial"] for r in results]
                    write_json(meta_path, metadata)
                    print(
                        f"{label}: {trial['metrics'][0]['success_rps']:.1f} RPS, {trial['metrics'][0]['errors']} errors",
                        flush=True,
                    )
                if pair[0] != pair[1]:
                    raise RuntimeError("Input traces differ between paired configurations")
        aggregate(output, results)
        metadata.update(
            status="completed",
            finished_at=datetime.now(UTC).isoformat(),
            measured_requests=sum(r["metrics"][0]["requests"] for r in results),
            errors=sum(r["metrics"][0]["errors"] for r in results),
        )
        write_json(meta_path, metadata)
        write_json(output / "validation.json", audit(output))
    except BaseException as exc:
        metadata.update(status="failed", error=type(exc).__name__)
        write_json(meta_path, metadata)
        raise
    return output
