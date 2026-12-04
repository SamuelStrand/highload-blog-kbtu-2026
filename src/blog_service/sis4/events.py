"""At-least-once outbox delivery. Every invalidation chooses a fresh generation."""

import asyncio
import json
import logging
import os
from uuid import UUID, uuid4

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from sqlalchemy import text

TOPIC = "blog.invalidations.v1"
GROUP = "blog-cache-v1"


async def record_event(session, kind, parent_id):
    if "read_cache" in session.info:
        await session.execute(
            text("INSERT INTO outbox_events(id,kind,parent_id) VALUES (:id,:kind,:parent)"),
            {"id": uuid4(), "kind": kind, "parent": parent_id},
        )


async def relay(engine):
    producer = AIOKafkaProducer(
        bootstrap_servers=os.environ["KAFKA_BOOTSTRAP"],
        enable_idempotence=True,
        request_timeout_ms=5000,
    )
    try:
        await producer.start()
        while True:
            async with engine.begin() as conn:
                rows = (
                    (
                        await conn.execute(
                            text("""
                    SELECT id,kind,parent_id FROM outbox_events WHERE published_at IS NULL
                    ORDER BY created_at,id LIMIT 32 FOR UPDATE SKIP LOCKED
                """)
                        )
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    await asyncio.wait_for(
                        producer.send_and_wait(
                            TOPIC,
                            json.dumps(dict(row), default=str).encode(),
                            key=str(row["parent_id"]).encode(),
                        ),
                        timeout=8,
                    )
                    await conn.execute(
                        text("UPDATE outbox_events SET published_at=now() WHERE id=:id"),
                        {"id": row["id"]},
                    )
            if not rows:
                await asyncio.sleep(0.2)
    finally:
        await producer.stop()


async def consume(redis):
    consumer = AIOKafkaConsumer(
        TOPIC,
        bootstrap_servers=os.environ["KAFKA_BOOTSTRAP"],
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    try:
        await consumer.start()
        async for message in consumer:
            event = json.loads(message.value)
            group = {"PostCreated": "author", "CommentCreated": "comments"}[event["kind"]]
            parent = UUID(event["parent_id"])
            await redis.set(f"gen:{group}:{parent}", uuid4().hex, ex=3600)
            await consumer.commit(
                {TopicPartition(message.topic, message.partition): message.offset + 1}
            )
    finally:
        await consumer.stop()


async def supervise(run):
    delay = 1
    while True:
        try:
            await run()
        except Exception as exc:
            logging.warning("Worker disconnected (%s). Retrying in %ss", type(exc).__name__, delay)
            await asyncio.sleep(delay)
            delay = min(8, delay * 2)
