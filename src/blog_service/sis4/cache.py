"""Cache-aside with generation-scoped pages and bounded database fallback."""

import asyncio
import hashlib
import random
import time
from collections import Counter
from uuid import uuid4

from redis.exceptions import RedisError
from sqlalchemy import event

from blog_service.core.errors import APIError


class ReadCache:
    def __init__(self, redis, enabled=True, capacity=4):
        self.redis = redis
        self.enabled = enabled
        self.capacity = capacity
        self.fallbacks = 0
        self.retry_at = 0.0
        self.metrics = Counter()

    def instrument(self, engine):
        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def count_sql(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                self.metrics["db_selects"] += 1

    def unavailable(self):
        self.metrics["redis_errors"] += 1
        self.retry_at = time.monotonic() + 2

    async def fallback(self, read):
        if self.fallbacks >= self.capacity:
            self.metrics["fallback_rejected"] += 1
            raise APIError(503, "fallback_busy", "Database fallback is busy.", {"Retry-After": "1"})
        self.fallbacks += 1
        self.metrics["fallback"] += 1
        self.metrics["source_reads"] += 1
        try:
            return await read()
        finally:
            self.fallbacks -= 1

    async def get(self, group, page, ttl, model, read):
        self.metrics["reads"] += 1
        if not self.enabled:
            self.metrics["source_reads"] += 1
            return await read()
        if time.monotonic() < self.retry_at:
            return await self.fallback(read)
        try:
            generation = "immutable"
            if page is not None:
                version_key = "gen:" + group
                generation = await self.redis.get(version_key)
                if generation is None:
                    await self.redis.set(version_key, uuid4().hex, nx=True, ex=3600)
                    generation = await self.redis.get(version_key)
                    if generation is None:
                        return await self.fallback(read)
            suffix = hashlib.sha256((page or "").encode()).hexdigest()
            key = f"data:{group}:{generation}:{suffix}"
            value = await self.redis.get(key)
        except (RedisError, OSError, asyncio.TimeoutError):
            self.unavailable()
            return await self.fallback(read)
        if value is not None:
            self.metrics["hits"] += 1
            return model.model_validate_json(value)
        self.metrics["misses"] += 1
        self.metrics["source_reads"] += 1
        result = model.model_validate(await read())
        try:
            await self.redis.set(key, result.model_dump_json(), ex=ttl + random.randint(0, 2))
        except (RedisError, OSError, asyncio.TimeoutError):
            self.unavailable()
        return result


async def cached(session, group, page, ttl, model, read):
    cache = session.info.get("read_cache")
    if cache is None:
        return await read()
    return await cache.get(group, page, ttl, model, read)
