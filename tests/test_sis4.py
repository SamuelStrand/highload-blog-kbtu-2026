import asyncio

import pytest
from redis.exceptions import ConnectionError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from blog_service.core.errors import APIError
from blog_service.posts.schemas import PostCreate, PostPage
from blog_service.posts.service import create_post
from blog_service.seed import DEMO_USER_ID
from blog_service.sis4.cache import ReadCache


class MemoryStore:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, *, nx=False, ex=None):
        if not nx or key not in self.values:
            self.values[key] = value


async def test_old_generation_cannot_repopulate_current_page():
    store = MemoryStore()
    cache = ReadCache(store)
    calls = 0

    async def read():
        nonlocal calls
        calls += 1
        if calls == 1:
            await store.set("gen:author:x", "after-commit")
        return PostPage(items=[], next_cursor=None)

    for page in ("20:first", "20:first", "20:first", "1:first", "20:cursor"):
        await cache.get("author:x", page, 20, PostPage, read)
    assert calls == 4
    assert cache.metrics["hits"] == 1


async def test_outage_fallback_is_bounded():
    class Down(MemoryStore):
        async def get(self, key):
            raise ConnectionError("offline")

    cache = ReadCache(Down(), capacity=1)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def read():
        entered.set()
        await resume.wait()
        return PostPage(items=[], next_cursor=None)

    first = asyncio.create_task(cache.get("post:x", None, 60, PostPage, read))
    await entered.wait()
    try:
        with pytest.raises(APIError) as error:
            await cache.get("post:y", None, 60, PostPage, read)
        assert error.value.status == 503
    finally:
        resume.set()
        await first
    assert cache.metrics["fallback_rejected"] == 1


async def test_outbox_replay_and_rollback(engine, monkeypatch):
    # A temporary outbox keeps this integration test independent of SIS-2 migrations.
    async with engine.connect() as conn:
        await conn.execute(
            text("""CREATE TEMP TABLE outbox_events(
            id uuid PRIMARY KEY, kind text, parent_id uuid)""")
        )
        await conn.commit()
        async with AsyncSession(conn, info={"read_cache": True}) as session:
            post = PostCreate(title="SIS4", body="delivery")
            first = await create_post(session, DEMO_USER_ID, "event-check", post)
            again = await create_post(session, DEMO_USER_ID, "event-check", post)
            assert first.body == again.body
            assert await session.scalar(text("SELECT count(*) FROM outbox_events")) == 1

            async def fail():
                raise RuntimeError("before commit")

            monkeypatch.setattr(session, "commit", fail)
            with pytest.raises(RuntimeError):
                await create_post(session, DEMO_USER_ID, "rolled-back", post)
            await session.rollback()
            assert await session.scalar(text("SELECT count(*) FROM outbox_events")) == 1
            assert await session.scalar(text("SELECT count(*) FROM posts WHERE title='SIS4'")) == 1
