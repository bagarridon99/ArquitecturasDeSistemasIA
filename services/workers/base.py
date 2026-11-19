"""Shared entry point for the queue workers."""
import asyncio
import json

from aio_pika.abc import AbstractIncomingMessage
from prometheus_client import start_http_server

from common.mq import consume

DECISIONS = {"approve", "review", "block"}
MODES = {"model", "fallback"}


def parse_event(message: AbstractIncomingMessage) -> dict:
    """Decode and validate an event; a malformed message raises and ends in the DLQ."""
    event = json.loads(message.body)
    for field in ("transaction_id", "customer_ref", "decision", "mode", "features", "event_ts_ms"):
        if field not in event:
            raise ValueError(f"missing field {field}")
    if event["decision"] not in DECISIONS or event["mode"] not in MODES:
        raise ValueError("invalid decision or mode")
    if not isinstance(event["features"], dict):
        raise ValueError("features must be an object")
    return event


def run(queue: str, handler, setup=None, prefetch: int = 20) -> None:
    async def main():
        start_http_server(9100)
        if setup is not None:
            await setup()
        await consume(queue, handler, prefetch=prefetch)

    asyncio.run(main())
