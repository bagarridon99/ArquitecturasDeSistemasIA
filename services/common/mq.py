"""RabbitMQ helpers: publisher with confirms and a consumer with manual ack."""
import asyncio
import logging
from typing import Awaitable, Callable

import aio_pika
from aio_pika.abc import AbstractIncomingMessage

from common.config import DELIVERY_LIMIT, EXCHANGE_EVENTS, RABBITMQ_URL

log = logging.getLogger("mq")


async def connect(url: str = RABBITMQ_URL, attempts: int = 30) -> aio_pika.abc.AbstractRobustConnection:
    """Connect with backoff: RabbitMQ may still be starting."""
    for attempt in range(1, attempts + 1):
        try:
            return await aio_pika.connect_robust(url)
        except Exception as exc:
            wait = min(2 * attempt, 10)
            log.warning("rabbitmq not ready (%s), retry in %ss", exc, wait)
            await asyncio.sleep(wait)
    raise RuntimeError("could not connect to RabbitMQ")


class Publisher:
    """Publishes persistent messages to the events exchange and waits for the confirm."""

    def __init__(self):
        self.connection = None
        self.exchange = None

    async def start(self):
        self.connection = await connect()
        channel = await self.connection.channel(publisher_confirms=True)
        self.exchange = await channel.declare_exchange(
            EXCHANGE_EVENTS, aio_pika.ExchangeType.TOPIC, durable=True)

    async def publish(self, routing_key: str, body: bytes, timeout: float = 0.2) -> None:
        message = aio_pika.Message(
            body, content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT)
        await self.exchange.publish(message, routing_key=routing_key, timeout=timeout)

    @property
    def is_open(self) -> bool:
        return self.connection is not None and not self.connection.is_closed

    async def close(self):
        if self.connection is not None:
            await self.connection.close()


Handler = Callable[[AbstractIncomingMessage], Awaitable[None]]


async def consume(queue_name: str, handler: Handler, prefetch: int = 20) -> None:
    """Consume `queue_name` forever. The handler acks on success; an exception requeues
    the message, and on the third failed delivery it is rejected so the dead-letter
    exchange moves it to q.dlq (the queue's own x-delivery-limit is a safety net: it
    allows three redeliveries on top of the first delivery).
    """
    connection = await connect()
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=prefetch)
    queue = await channel.get_queue(queue_name, ensure=True)

    async def on_message(message: AbstractIncomingMessage):
        attempt = int(message.headers.get("x-delivery-count", 0)) + 1 if message.headers else 1
        try:
            await handler(message)
            await message.ack()
        except Exception as exc:
            log.warning("queue=%s attempt=%s failed: %s", queue_name, attempt, exc)
            await message.nack(requeue=attempt < DELIVERY_LIMIT)

    await queue.consume(on_message)
    log.info("consuming %s", queue_name)
    await asyncio.Future()
