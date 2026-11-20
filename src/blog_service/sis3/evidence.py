"""SQL plans and independent checks of the workload used for the SIS3 comparisons."""

import hashlib
import json
import ssl
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import httpx

from blog_service.core.pagination import decode_cursor
from blog_service.sis3.cluster import connection, status, wait_replay
from blog_service.sis3.dataset import VARIANTS, prepare_dataset, seed_id
from blog_service.sis3.runtime import trial_server
from blog_service.users.auth import issue_token


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
    pending.replace(path)


def queries(fixture):
    yield (
        "post_by_id",
        "SELECT id, author_id, title, body, created_at FROM posts WHERE id=$1",
        [seed_id("post", 203)],
    )
    yield "comment_parent_check", "SELECT id FROM posts WHERE id=$1", [seed_id("post", 0)]
    for key, table, column in (("feeds", "posts", "author_id"), ("threads", "comments", "post_id")):
        for label, sample in (("hot", fixture[key][0]), ("regular", fixture[key][-1])):
            for deep in (False, True):
                if deep and not sample["cursor"]:
                    continue
                args = [UUID(sample["id"])]
                where = f"{column}=$1"
                if deep:
                    where += " AND (created_at,id)<($2,$3)"
                    args.extend(decode_cursor(sample["cursor"]))
                query = (
                    f"SELECT * FROM {table} WHERE {where} ORDER BY created_at DESC,id DESC LIMIT 21"
                )
                yield f"{table}_{label}_{'deep' if deep else 'first'}", query, args


async def capture_plans(lab, directory, smoke):
    digest = {}
    evidence = {}
    for variant in VARIANTS:
        fixture = await prepare_dataset(lab, variant, smoke)
        reports = {}
        async with connection(lab) as conn:
            for name, sql, args in queries(fixture):
                plan = json.loads(
                    await conn.fetchval(
                        "EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) " + sql, *args
                    )
                )[0]
                rows = await conn.fetch(sql, *args)
                signature = hashlib.sha256(
                    json.dumps([list(r) for r in rows], default=str, separators=(",", ":")).encode()
                ).hexdigest()
                if digest.setdefault(name, signature) != signature:
                    raise RuntimeError(f"Page contents changed for {variant}/{name}")
                reports[name] = {
                    "sql": sql,
                    "parameters": args,
                    "returned_rows": len(rows),
                    "result_sha256": signature,
                    "explain": plan,
                }
            reports["table_bytes"] = dict(
                await conn.fetch("""SELECT name,
                CASE WHEN name = 'posts' AND EXISTS(SELECT FROM pg_partitioned_table WHERE partrelid='posts'::regclass)
                     THEN (SELECT sum(pg_total_relation_size(relid))::bigint FROM pg_partition_tree('posts') WHERE isleaf)
                     ELSE pg_total_relation_size(name::regclass) END AS bytes
                FROM unnest(ARRAY['posts','comments']) AS name""")
            )
        write_json(directory / f"{variant}.json", reports)
        evidence[variant] = reports
    return evidence


async def verify_live(lab, fixture):
    """Called on a freshly restored hash8 database, before the next trial's reset."""
    checks = {"replication": await status(lab)}
    async with connection(lab) as primary, connection(lab, standby=True) as standby:
        checks["partitions"] = await primary.fetchval(
            "SELECT count(*) FROM pg_inherits WHERE inhparent='posts'::regclass"
        )
        if checks["partitions"] != 8:
            raise RuntimeError("Expected eight post partitions")
        for conn in (primary, standby):
            actual = tuple(
                await conn.fetchrow(
                    "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM posts), (SELECT count(*) FROM comments)"
                )
            )
            if actual != tuple(fixture[key] for key in ("users", "posts", "comments")):
                raise RuntimeError("Restored database differs from the fixture")
        try:
            await standby.execute(
                "INSERT INTO users(id,handle) VALUES ($1,'replica_probe')", uuid4()
            )
        except asyncpg.ReadOnlySQLTransactionError as exc:
            checks["standby_write_rejected_sqlstate"] = exc.sqlstate
        else:
            raise RuntimeError("Standby accepted a write")
        try:
            async with primary.transaction():
                await primary.execute(
                    "INSERT INTO comments(id,post_id,author_id,body) VALUES($1,$2,$3,'fk probe')",
                    uuid4(),
                    uuid4(),
                    UUID(fixture["writer"]),
                )
                raise RuntimeError("Missing post foreign key")
        except asyncpg.ForeignKeyViolationError as exc:
            checks["foreign_key_sqlstate"] = exc.sqlstate

    settings = lab.app_settings()
    tls = ssl.create_default_context(cafile=str(settings.ca_file))
    token = issue_token(fixture["writer"], settings)
    hdr = {"Authorization": f"Bearer {token}", "Idempotency-Key": f"sis3-check-{uuid4().hex}"}
    payload = {"title": "Replica visibility", "body": "One durable post"}
    async with (
        trial_server(lab, "split_replica") as (base, metrics),
        httpx.AsyncClient(
            base_url=base, http2=True, verify=tls, trust_env=False, timeout=10
        ) as client,
    ):
        metrics.reset()
        create = await client.post("/v1/posts", json=payload, headers=hdr)
        replay = await client.post("/v1/posts", json=payload, headers=hdr)
        conflict = await client.post(
            "/v1/posts", json={**payload, "body": "different"}, headers=hdr
        )
        if (
            create.status_code != 201
            or replay.status_code != 201
            or create.content != replay.content
            or conflict.status_code != 409
        ):
            raise RuntimeError("Idempotent write or conflict check failed")
        new_id = create.json()["id"]
        point = await client.get("/v1/posts/" + new_id)
        if point.status_code != 200 or point.json()["id"] != new_id or metrics["lists"].checkouts:
            raise RuntimeError("Point read on primary failed")
        checks["strong_read_and_replay"] = {
            "id": new_id,
            "statuses": [r.status_code for r in (create, replay, conflict, point)],
        }
        async with connection(lab) as primary:
            post_count, receipt_count = await primary.fetchrow(
                "SELECT (SELECT count(*) FROM posts WHERE author_id=$1 AND title=$2),"
                " (SELECT count(*) FROM idempotency_records WHERE user_id=$1 "
                "AND operation='create_post' AND idem_key=$3)",
                UUID(fixture["writer"]),
                payload["title"],
                hdr["Idempotency-Key"],
            )
            if (post_count, receipt_count) != (1, 1):
                raise RuntimeError("Replayed POST did not leave exactly one post and one receipt")
            checks["stored_after_retry"] = {"posts": post_count, "receipts": receipt_count}
        checks["visibility_lsn"] = await wait_replay(lab)
        metrics.reset()
        listing = await client.get(f"/v1/authors/{fixture['writer']}/posts")
        if new_id not in [row["id"] for row in listing.json()["items"]]:
            raise RuntimeError("Committed post missing on standby after replay")
        for path in (
            f"/v1/authors/{fixture['feeds'][0]['id']}/posts",
            f"/v1/posts/{fixture['threads'][0]['id']}/comments",
        ):
            first = await client.get(path)
            second = await client.get(path, params={"cursor": first.json()["next_cursor"]})
            if any(r.status_code != 200 or r.http_version != "HTTP/2" for r in (first, second)):
                raise RuntimeError("Expected a successful HTTP/2 page")
            items = first.json()["items"] + second.json()["items"]
            if len(items) != 40 or len({x["id"] for x in items}) != 40:
                raise RuntimeError("Cursor pages overlap or are incomplete")
            keys = [(x["created_at"], x["id"]) for x in items]
            if keys != sorted(keys, reverse=True):
                raise RuntimeError("Pages are not sorted by the composite cursor")
        if metrics["primary"].checkouts or metrics["lists"].checkouts != 5:
            raise RuntimeError("List requests used the wrong pool")
        checks["five_list_reads"] = metrics.snapshot()
        if any(r.http_version != "HTTP/2" for r in (create, replay, conflict, point, listing)):
            raise RuntimeError("Protocol fallback")
    return checks
