"""Notifier: q.notify -> simulated webhook (log line)."""
import json

from prometheus_client import Counter

from common.logging_setup import setup_logging
from workers.base import parse_event, run

log = setup_logging("notifier")
SENT = Counter("notifications_sent_total", "Simulated webhook notifications", ["decision"])


async def handle(message):
    event = parse_event(message)
    log.info("WEBHOOK POST (simulated) %s", json.dumps({
        "transaction_id": event["transaction_id"], "decision": event["decision"],
        "mode": event["mode"], "amount_clp": event.get("amount_clp")}))
    SENT.labels(event["decision"]).inc()


if __name__ == "__main__":
    run("q.notify", handle)
