"""Exercise cache invalidation and dependency outages in the dedicated kind lab."""

import json
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from bench import K, app, k, setup

CLIENT = """
import json,sys,httpx
method,path,body,headers=json.load(sys.stdin)
r=httpx.request(method,'http://api:8000'+path,json=body,headers=headers,timeout=5)
print(json.dumps([r.status_code,r.json()]))
"""


def request(method, path, body=None, headers=None):
    return json.loads(
        k(
            "exec",
            "-i",
            "results-reader",
            "--",
            "python",
            "-c",
            CLIENT,
            data=json.dumps([method, path, body, headers or {}]),
        )
    )


def wait(test, timeout=90):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if test():
            return round(time.monotonic() - start, 2)
        time.sleep(1)
    raise TimeoutError("Recovery condition not reached")


@contextmanager
def outage(resource, label):
    k("scale", resource, "--replicas=0")
    try:
        wait(lambda: not k("get", "pods", "-l", "app=" + label, "-o", "name"))
        yield
    finally:
        k("scale", resource, "--replicas=1")
        k("rollout", "status", resource, "--timeout=180s")


def verify():
    setup()
    k("delete", "hpa", "api", "--ignore-not-found")
    k("scale", "deployment/api", "--replicas=1")
    k("set", "env", "deployment/api", "CACHE_ENABLED=1")
    k("rollout", "status", "deploy/api")
    fixture = json.loads(app("fixture"))
    author = fixture["authors"][0]
    post = fixture["posts"][0]
    point = "/v1/posts/" + post
    feed = "/v1/authors/" + author + "/posts"
    results = {}
    run = str(time.time_ns())

    def create(path, body, key):
        code, value = request(
            "POST",
            path,
            body,
            {"Authorization": "Bearer " + fixture["token"], "Idempotency-Key": run + "-" + key},
        )
        assert code == 201, (code, value)
        return value["id"]

    k("exec", "deploy/redis", "--", "redis-cli", "FLUSHDB")
    assert request("GET", point)[0] == 200
    metrics = request("GET", "/metrics")[1]
    assert request("GET", point)[0] == 200
    after = request("GET", "/metrics")[1]
    assert after["hits"] > metrics.get("hits", 0)
    assert metrics["source_reads"] == after["source_reads"]
    results["point_repeat"] = {
        "hits_before": metrics.get("hits", 0),
        "hits_after": after["hits"],
        "additional_source_reads": after["source_reads"] - metrics["source_reads"],
    }

    def versions(kind, identifier):
        return k("exec", "deploy/redis", "--", "redis-cli", "GET", f"gen:{kind}:{identifier}")

    for parent, resource, label in [
        ("author", "statefulset/kafka", "kafka"),
        ("comments", "deployment/consumer", "consumer"),
    ]:
        path = feed if parent == "author" else point + "/comments"
        identifier = author if parent == "author" else post
        assert request("GET", path + "?limit=1")[0] == 200
        assert request("GET", path + "?limit=2")[0] == 200
        with outage(resource, label):
            before = versions(parent, identifier)
            payload = {"title": "fault check", "body": run} if parent == "author" else {"body": run}
            write = "/v1/posts" if parent == "author" else path
            new = create(write, payload, label)
            assert create(write, payload, label) == new
            evidence = json.loads(app("backlog"))
            if label == "kafka":
                assert evidence["pending"] >= 1
        recovery = wait(lambda: versions(parent, identifier) not in ("", before))
        # Model a lost publisher acknowledgment: the same committed event is sent again.
        if label == "kafka":
            generation = versions(parent, identifier)
            event_id = k(
                "exec",
                "postgres-0",
                "--",
                "psql",
                "-At",
                "-U",
                "blog",
                "-d",
                "sis4_blog",
                "-c",
                "SELECT id FROM outbox_events WHERE kind='PostCreated' ORDER BY created_at DESC LIMIT 1",
            )
            from uuid import UUID

            event_id = str(UUID(event_id))
            k(
                "exec",
                "postgres-0",
                "--",
                "psql",
                "-U",
                "blog",
                "-d",
                "sis4_blog",
                "-c",
                f"UPDATE outbox_events SET published_at=NULL WHERE id='{event_id}'",
            )
            wait(lambda: versions(parent, identifier) not in ("", generation))
            results["duplicate_delivery"] = {"event_id": event_id, "invalidated_again": True}
        for limit in (1, 2):
            assert request("GET", path + "?limit=" + str(limit))[1]["items"][0]["id"] == new
        wait(lambda: json.loads(app("backlog"))["pending"] == 0)
        results[label] = {
            "idempotent_replay": True,
            "backlog_during": evidence,
            "observed_recovery_seconds_after_rollout": recovery,
            "pages_verified": [1, 2],
        }
    with outage("deployment/redis", "redis"):
        assert request("GET", point)[0] == 200
        results["redis_outage"] = request("GET", "/metrics")[1]
        assert results["redis_outage"].get("fallback", 0) > 0

    def cache_back():
        initial = request("GET", "/metrics")[1].get("hits", 0)
        request("GET", point)
        request("GET", point)
        return request("GET", "/metrics")[1].get("hits", 0) > initial

    results["redis_recovery_seconds"] = wait(cache_back)

    k("scale", "deploy/api", "--replicas=2")
    k("rollout", "status", "deploy/api")
    pod = json.loads(k("get", "pod", "-l", "app=api", "-o", "json"))["items"][0]["metadata"]["name"]
    probe = """import httpx,time,json
rows=[]
for _ in range(70):
 t=time.monotonic()
 try: code=httpx.get('http://api:8000/live',timeout=1).status_code
 except httpx.HTTPError: code=0
 rows.append([round(time.monotonic()-t,3),code])
 time.sleep(.15)
print(json.dumps(rows))
"""
    with subprocess.Popen(
        K + ["exec", "results-reader", "--", "python", "-c", probe],
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        time.sleep(2)
        start = time.monotonic()
        k("delete", "pod", pod, "--wait=false")
        k("rollout", "status", "deploy/api", "--timeout=90s")
        seconds = time.monotonic() - start
        rows = json.loads(proc.communicate(timeout=50)[0])
    results["pod_termination"] = {
        "observations": rows,
        "ready_seconds": round(seconds, 2),
        "errors": sum(code != 200 for _, code in rows),
    }
    return results


if __name__ == "__main__":
    try:
        data = verify()
        Path(sys.argv[1]).write_text(json.dumps(data, indent=2))
        print("Fault checks passed.")
    finally:
        k("apply", "-f", str(Path(__file__).with_name("hpa.yaml")))
