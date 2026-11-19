"""Feature updater: q.features -> Redis 5-minute window per customer."""
import time

import redis.asyncio as aioredis
from prometheus_client import Counter

from common import feature_store
from common.config import REDIS_URL
from workers.base import parse_event, run

UPDATED = Counter("feature_updates_total", "Events applied to the online feature store")
client = aioredis.Redis.from_url(REDIS_URL)


async def handle(message):
    event = parse_event(message)
    amount = event["features"].get("Amount")
    if amount is None:
        amount = event.get("amount_clp", 0) / 1000
    now_ms = int(time.time() * 1000)
    async with client.pipeline(transaction=False) as pipe:
        feature_store.queue_add(pipe, event["customer_ref"], event["transaction_id"], amount,
                                feature_store.effective_ts(event["event_ts_ms"], now_ms))
        await pipe.execute()
    UPDATED.inc()


if __name__ == "__main__":
    run("q.features", handle)
