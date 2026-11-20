"""Immutable PostgreSQL template databases for paired experiments on the blog schema."""

import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from blog_service.core.pagination import encode_cursor
from blog_service.sis3.cluster import connection, migrate, wait_replay

VARIANTS = ("flat", "noindex", "hash8")
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
DATASET_VERSION = "sis3-v1"
FEED_INDEXES = ("ix_posts_author_created_id", "ix_comments_post_created_id")


def counts(smoke):
    return (40, 2000, 10000) if smoke else (1000, 100_000, 500_000)


def seed_id(kind, i):
    return uuid5(NAMESPACE_URL, f"https://sis3.local/{kind}/{i}")


def _body(kind, i, size):
    return hashlib.shake_128(f"{kind}/{i}".encode()).hexdigest(size // 2)


@asynccontextmanager
async def exclusive(lab):
    """Only one command may replace the live database or build templates at once."""
    async with connection(lab, database="postgres") as guard:
        if not await guard.fetchval("SELECT pg_try_advisory_lock(55433, 55434)"):
            raise RuntimeError("Another SIS3 experiment is using this cluster")
        yield


def _template(variant, smoke):
    if variant not in VARIANTS:
        raise ValueError(f"Unknown schema variant: {variant}")
    return f"sis3_tpl_{'smoke' if smoke else 'full'}_{variant}"


async def _load(conn, smoke):
    users, posts, comments = counts(smoke)
    user_ids = [seed_id("user", i) for i in range(users)]
    post_ids = [seed_id("post", i) for i in range(posts)]
    hot_authors = max(2, users // 100)
    hot_posts = 8 if smoke else 128
    await conn.copy_records_to_table(
        "users",
        columns=("id", "handle", "created_at"),
        records=((u, f"sis3_{i}", EPOCH) for i, u in enumerate(user_ids)),
    )
    for start in range(0, posts, 5000):
        rows = []
        for i in range(start, min(start + 5000, posts)):
            author = (
                (i // 3) % hot_authors if i % 3 == 0 else hot_authors + i % (users - hot_authors)
            )
            rows.append(
                (
                    post_ids[i],
                    user_ids[author],
                    f"Seed post {i}",
                    _body("post", i, 512),
                    EPOCH + timedelta(seconds=i),
                )
            )
        await conn.copy_records_to_table(
            "posts", columns=("id", "author_id", "title", "body", "created_at"), records=rows
        )
    for start in range(0, comments, 5000):
        rows = []
        for i in range(start, min(start + 5000, comments)):
            post = (
                (i // 3) % hot_posts if i % 3 != 2 else hot_posts + (i // 3) % (posts - hot_posts)
            )
            rows.append(
                (
                    seed_id("comment", i),
                    post_ids[post],
                    user_ids[i % users],
                    _body("comment", i, 128),
                    EPOCH + timedelta(seconds=i),
                )
            )
        await conn.copy_records_to_table(
            "comments", columns=("id", "post_id", "author_id", "body", "created_at"), records=rows
        )


async def _partition(conn):
    # The parent PRIMARY KEY contains the whole partition key, so comments can still reference id.
    await conn.execute("""
        ALTER TABLE comments DROP CONSTRAINT comments_post_id_fkey;
        ALTER TABLE posts RENAME TO posts_before_partitioning;
        ALTER INDEX posts_pkey RENAME TO posts_old_pkey;
        ALTER INDEX ix_posts_author_created_id RENAME TO ix_posts_old_feed;
        CREATE TABLE posts (LIKE posts_before_partitioning INCLUDING DEFAULTS,
            PRIMARY KEY (id), FOREIGN KEY (author_id) REFERENCES users(id)) PARTITION BY HASH(id);
    """)
    for i in range(8):
        await conn.execute(
            f"CREATE TABLE posts_p{i} PARTITION OF posts FOR VALUES WITH (MODULUS 8, REMAINDER {i})"
        )
    await conn.execute("""
        INSERT INTO posts SELECT * FROM posts_before_partitioning;
        CREATE INDEX ix_posts_author_created_id ON posts(author_id, created_at DESC, id DESC);
        ALTER TABLE comments ADD CONSTRAINT comments_post_id_fkey FOREIGN KEY(post_id) REFERENCES posts(id);
    """)
    different = await conn.fetchval("""
        SELECT EXISTS(SELECT FROM posts a FULL JOIN posts_before_partitioning b USING(id)
          WHERE a.id IS NULL OR b.id IS NULL OR
             (a.author_id,a.title,a.body,a.created_at) IS DISTINCT FROM
             (b.author_id,b.title,b.body,b.created_at))
    """)
    if different:
        raise RuntimeError("Partition migration changed post contents")
    await conn.execute("DROP TABLE posts_before_partitioning")


async def _analyze(conn, variant):
    for name in ["users", "posts", "comments", "idempotency_records"]:
        await conn.execute(f"ANALYZE {name}")
    if variant == "hash8":
        for i in range(8):
            await conn.execute(f"ANALYZE posts_p{i}")


async def _manifest(conn, smoke):
    users, posts, comments = counts(smoke)
    manifest = {
        "version": DATASET_VERSION,
        "users": users,
        "posts": posts,
        "comments": comments,
        "post_body_bytes": 512,
        "comment_body_bytes": 128,
        "writer": str(seed_id("user", users - 1)),
        "feeds": [],
        "threads": [],
    }
    for key, table, column, kind, indices in (
        ("feeds", "posts", "author_id", "user", [0, 1, *range(12, 28)]),
        ("threads", "comments", "post_id", "post", [0, 1, 2, 3, *range(155, 171)]),
    ):
        for i in indices:
            parent = seed_id(kind, i)
            row = await conn.fetchrow(
                f"SELECT created_at, id FROM {table} WHERE {column}=$1 "
                "ORDER BY created_at DESC, id DESC OFFSET 39 LIMIT 1",
                parent,
            )
            manifest[key].append(
                {"id": str(parent), "cursor": encode_cursor(*row) if row else None}
            )
    return manifest


async def _ensure_template(lab, admin, variant, smoke):
    name = _template(variant, smoke)
    marker = f"{DATASET_VERSION}/{name}/ready"
    existing = await admin.fetchrow(
        "SELECT shobj_description(oid,'pg_database') AS state FROM pg_database WHERE datname=$1",
        name,
    )
    if existing and existing["state"] == marker:
        return name
    if existing:
        raise RuntimeError(
            f"Incomplete template {name} in SIS3 laboratory. Inspect its state before replacing it."
        )
    source = "template0" if variant == "flat" else await _ensure_template(lab, admin, "flat", smoke)
    await admin.execute(f'CREATE DATABASE "{name}" WITH TEMPLATE "{source}" STRATEGY FILE_COPY')
    try:
        if variant == "flat":
            await migrate(lab, name)
        async with connection(lab, database=name) as conn, conn.transaction():
            if variant == "flat":
                await _load(conn, smoke)
            elif variant == "noindex":
                for index in FEED_INDEXES:
                    await conn.execute(f"DROP INDEX {index}")
            else:
                await _partition(conn)
            await _analyze(conn, variant)
            actual = tuple(
                await conn.fetchrow(
                    "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM posts), (SELECT count(*) FROM comments)"
                )
            )
            if actual != counts(smoke):
                raise RuntimeError(f"Incorrect dataset cardinalities: {actual}")
            if variant == "flat":
                await conn.execute("CREATE TABLE sis3_fixture (manifest jsonb NOT NULL)")
                await conn.execute(
                    "INSERT INTO sis3_fixture VALUES ($1::jsonb)",
                    json.dumps(await _manifest(conn, smoke)),
                )
        await admin.execute(f"""COMMENT ON DATABASE "{name}" IS '{marker}'""")
    except BaseException:
        await admin.execute(f'DROP DATABASE "{name}"')
        raise
    return name


async def prepare_dataset(lab, variant, smoke=False):
    """Replace only sis3_blog on the verified local SIS3 primary, with no active app sessions."""
    async with connection(lab, database="postgres") as admin:
        template = await _ensure_template(lab, admin, variant, smoke)
        await admin.execute("DROP DATABASE IF EXISTS sis3_blog")
        await admin.execute(
            f'CREATE DATABASE sis3_blog WITH TEMPLATE "{template}" STRATEGY FILE_COPY'
        )
    # Cumulative planner statistics in pg_statistic are copied with the database.
    await wait_replay(lab)
    async with connection(lab) as conn:
        return json.loads(await conn.fetchval("SELECT manifest::text FROM sis3_fixture"))
