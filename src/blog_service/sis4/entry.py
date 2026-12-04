"""Container commands for API, jobs and workers."""

import argparse
import asyncio
import json
import os

from aiokafka import AIOKafkaConsumer, TopicPartition
from redis.asyncio import Redis
from sqlalchemy import text

from blog_service.core.config import Settings
from blog_service.core.database import create_engine
from blog_service.main import create_app
from blog_service.seed import DEMO_USER_ID, seed_database, seed_id
from blog_service.sis4.cache import ReadCache
from blog_service.sis4.events import GROUP, TOPIC, consume, relay, supervise
from blog_service.users.auth import issue_token


def redis_client():
    return Redis.from_url(
        os.environ["REDIS_URL"],
        decode_responses=True,
        socket_timeout=0.15,
        socket_connect_timeout=0.15,
    )


def app():
    return create_app(read_cache=ReadCache(redis_client(), os.getenv("CACHE_ENABLED", "1") == "1"))


async def run(command):
    settings = Settings.load()
    if command == "seed":
        print(json.dumps(await seed_database(settings)))
        return
    if command == "fixture":
        print(
            json.dumps(
                {
                    "token": issue_token(DEMO_USER_ID, settings, 14400),
                    "posts": [str(seed_id("post", i)) for i in range(100)],
                    "authors": [str(seed_id("user", i)) for i in range(10)],
                }
            )
        )
        return
    if command == "consumer":
        async with redis_client() as redis:
            await supervise(lambda: consume(redis))
        return
    engine = create_engine(settings)
    try:
        if command == "relay":
            await supervise(lambda: relay(engine))
        else:
            async with engine.begin() as conn:
                result = await conn.execute(
                    text("""
                    SELECT count(*) AS total, count(*) FILTER (WHERE published_at IS NULL) AS pending,
                    COALESCE(extract(epoch FROM now()-min(created_at)
                    FILTER (WHERE published_at IS NULL)),0)::float AS oldest_seconds FROM outbox_events
                """)
                )
                data = dict(result.mappings().one())
            if command == "telemetry":
                probe = AIOKafkaConsumer(
                    bootstrap_servers=os.environ["KAFKA_BOOTSTRAP"],
                    group_id=GROUP,
                    enable_auto_commit=False,
                )
                try:
                    await probe.start()
                    tp = TopicPartition(TOPIC, 0)
                    data["kafka_lag"] = (await probe.end_offsets([tp]))[tp] - (
                        await probe.committed(tp) or 0
                    )
                finally:
                    await probe.stop()
            print(json.dumps(data))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=["seed", "fixture", "consumer", "relay", "backlog", "telemetry"]
    )
    asyncio.run(run(parser.parse_args().command))
