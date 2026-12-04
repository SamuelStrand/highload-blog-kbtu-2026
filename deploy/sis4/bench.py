"""Run inside WSL from the repository root. Every kubectl command names the lab context."""

import argparse
import csv
import json
import subprocess
import time
from pathlib import Path

K = ["kubectl", "--context", "kind-sis4", "-n", "sis4"]
IMAGE = "blog-sis4:lab"
HERE = Path(__file__).resolve().parent


def k(*args, data=None, check=True):
    return subprocess.run(
        K + list(args), input=data, capture_output=True, text=True, check=check
    ).stdout.strip()


def apply(kind, name, spec):
    version = {"Job": "batch/v1", "PersistentVolumeClaim": "v1", "Pod": "v1"}[kind]
    k(
        "apply",
        "-f",
        "-",
        data=json.dumps(
            {"apiVersion": version, "kind": kind, "metadata": {"name": name}, "spec": spec}
        ),
    )


def app(*args):
    return k("exec", "deploy/api", "--", "python", "-m", "blog_service.sis4.entry", *args)


def setup():
    script = k(
        "create",
        "configmap",
        "load-script",
        "--from-file=load.js=" + str(HERE / "load.js"),
        "--dry-run=client",
        "-o",
        "yaml",
    )
    k("apply", "-f", "-", data=script)
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "load-fixture"},
        "stringData": {"config.json": app("fixture")},
    }
    k("apply", "-f", "-", data=json.dumps(secret))
    apply(
        "PersistentVolumeClaim",
        "load-results",
        {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "2Gi"}}},
    )
    apply(
        "Pod",
        "results-reader",
        {
            "containers": [
                {
                    "name": "reader",
                    "image": IMAGE,
                    "envFrom": [{"secretRef": {"name": "blog-env"}}],
                    "imagePullPolicy": "Never",
                    "command": ["sleep", "infinity"],
                    "volumeMounts": [{"name": "out", "mountPath": "/results"}],
                }
            ],
            "volumes": [volume()],
        },
    )
    k("wait", "--for=condition=Ready", "pod/results-reader", "--timeout=180s")


def volume():
    return {"name": "out", "persistentVolumeClaim": {"claimName": "load-results"}}


def reset(mode):
    k("delete", "hpa", "api", "--ignore-not-found")
    k("scale", "deploy/api", "--replicas=2" if mode == "D" else "--replicas=1")
    k("set", "env", "deploy/api", "CACHE_ENABLED=" + ("0" if mode == "A" else "1"))
    k("rollout", "status", "deploy/api", "--timeout=180s")
    # Restore only this cluster's isolated fixture between runs.
    sql = "TRUNCATE outbox_events,idempotency_records,comments,posts,users;"
    k(
        "exec",
        "postgres-0",
        "--",
        "psql",
        "-U",
        "blog",
        "-d",
        "sis4_blog",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        sql,
    )
    app("seed")
    k("exec", "deploy/redis", "--", "redis-cli", "FLUSHDB")
    if mode == "C":
        k("apply", "-f", str(HERE / "hpa.yaml"))


def sample(start):
    pods = json.loads(k("get", "pods", "-l", "app=api", "-o", "json"))["items"]
    counters = {}
    for pod in pods:
        name = pod["metadata"]["name"]
        raw = k(
            "get", "--raw", f"/api/v1/namespaces/sis4/pods/{name}:8000/proxy/metrics", check=False
        )
        if raw.startswith("{"):
            counters[name] = json.loads(raw)
    return {
        "seconds": round(time.monotonic() - start, 2),
        "pod_metrics": counters,
        "pod_cpu_memory": k("top", "pods", "--no-headers", check=False),
        "hpa": k(
            "get",
            "hpa",
            "api",
            "-o",
            "jsonpath={.status.currentReplicas}/{.status.desiredReplicas}",
            check=False,
        ),
        "backlog": json.loads(
            k(
                "exec",
                "results-reader",
                "--",
                "python",
                "-m",
                "blog_service.sis4.entry",
                "telemetry",
            )
        ),
    }


def trial(out, name, rate, warm, peak, cool):
    k("delete", "job", "load", "--ignore-not-found", "--wait=true")
    env = dict(RUN=name, RATE=rate, WARM=warm, PEAK=peak, COOL=cool)
    container = {
        "name": "load",
        "image": "grafana/k6:0.55.0",
        "args": ["run", "--quiet", "--out", f"csv=/results/{name}.csv.gz", "/script/load.js"],
        "env": [{"name": key, "value": str(value)} for key, value in env.items()],
        "resources": {"requests": {"cpu": "200m", "memory": "128Mi"}},
        "volumeMounts": [
            {"name": n, "mountPath": m}
            for n, m in [("out", "/results"), ("script", "/script"), ("fixture", "/fixture")]
        ],
    }
    pod = {
        "restartPolicy": "Never",
        "securityContext": {"fsGroup": 12345},
        "containers": [container],
        "volumes": [
            volume(),
            {"name": "script", "configMap": {"name": "load-script"}},
            {"name": "fixture", "secret": {"secretName": "load-fixture"}},
        ],
    }
    start = time.monotonic()
    trace = [sample(start)]
    apply("Job", "load", {"backoffLimit": 0, "template": {"spec": pod}})
    while time.monotonic() - start < warm + peak + cool + 240:
        status = json.loads(k("get", "job", "load", "-o", "json"))["status"]
        if status.get("failed"):
            raise RuntimeError(k("logs", "job/load")[-1600:])
        trace.append(sample(start))
        if status.get("succeeded"):
            break
        time.sleep(6)
    else:
        raise TimeoutError(name)
    (out / (name + "-timeline.json")).write_text(json.dumps(trace, indent=1))
    for suffix in (".json", ".csv.gz"):
        with (out / (name + suffix)).open("wb") as dest:
            subprocess.run(
                K + ["exec", "results-reader", "--", "cat", "/results/" + name + suffix],
                stdout=dest,
                check=True,
            )
    metrics = json.loads((out / (name + ".json")).read_text())["metrics"]

    def val(metric, key):
        return metrics.get(metric, {}).get("values", {}).get(key, 0)

    row = {
        "trial": name,
        "offered_rps": rate,
        "success_rps": val("successful{phase:peak}", "count") / peak,
        "errors": val("failed{phase:peak}", "count"),
        "dropped_all_phases": val("dropped_iterations", "count"),
        "p95_ms": val("success_latency{phase:peak}", "p(95)"),
        "p99_ms": val("success_latency{phase:peak}", "p(99)"),
        "max_ready_api": max(len(t["pod_metrics"]) for t in trace),
    }
    print(row, flush=True)
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=["smoke", "full"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--rate", type=int)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(exist_ok=args.resume, parents=True)
    rows = []
    if args.resume:
        with (args.output / "summary.csv").open() as src:
            rows = list(csv.DictReader(src))
        saved = json.loads((args.output / "environment.json").read_text())
        rates = {int(r["offered_rps"]) for r in rows if not r["trial"].startswith("cal-")}
        if saved["profile"] != args.profile or len(rates) != 1 or args.rate is not None:
            raise ValueError("Resume requires a matching profile and a recorded comparison rate.")
        args.rate = rates.pop()
        for row in rows:
            for suffix in (".json", ".csv.gz", "-timeline.json"):
                if not (args.output / (row["trial"] + suffix)).is_file():
                    raise ValueError("Missing evidence for " + row["trial"])
    setup()
    (args.output / ("environment-resume.json" if args.resume else "environment.json")).write_text(
        json.dumps(
            {
                "kubernetes": json.loads(k("version", "-o", "json")),
                "nodes": [
                    (n["metadata"]["name"], n["status"]["capacity"], n["status"]["nodeInfo"])
                    for n in json.loads(k("get", "nodes", "-o", "json"))["items"]
                ],
                "images": {
                    p["metadata"]["name"]: [
                        c.get("imageID") for c in p["status"].get("containerStatuses", [])
                    ]
                    for p in json.loads(k("get", "pods", "-o", "json"))["items"]
                },
                "k6": "grafana/k6:0.55.0",
                "profile": args.profile,
            },
            indent=2,
        )
    )
    smoke = args.profile == "smoke"
    rate = args.rate or 40
    if not smoke and args.rate is None:
        reset("B")
        for rate in (40, 80, 160, 320, 640):
            result = trial(args.output, "cal-" + str(rate), rate, 5, 30, 0)
            rows.append(result)
            if result["success_rps"] < rate * 0.95 or result["p99_ms"] > 120:
                break
        rate = max(60, round(rate * 1.5))
    repetitions = 1 if smoke else 3
    for rep in range(repetitions):
        modes = ("ABC", "BCA", "CAB")[rep]
        if not smoke and rep == 2:
            modes += "D"  # Fixed two-pod intervention at exactly the same offered rate.
        for mode in modes:
            if any(r["trial"] == f"{mode}-{rep + 1}" for r in rows):
                continue
            reset(mode)
            rows.append(
                trial(
                    args.output,
                    f"{mode}-{rep + 1}",
                    rate,
                    5 if smoke else 25,
                    12 if smoke else 100,
                    0 if smoke else 105,
                )
            )
            with (args.output / "summary.csv").open("w", newline="") as dest:
                writer = csv.DictWriter(dest, fieldnames=rows[0])
                writer.writeheader()
                writer.writerows(rows)
    k("apply", "-f", str(HERE / "hpa.yaml"))


if __name__ == "__main__":
    main()
