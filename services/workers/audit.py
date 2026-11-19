"""Audit worker: q.audit -> audit_log (append-only, idempotent by transaction_id)."""
from psycopg.types.json import Jsonb
from prometheus_client import Counter

from common.db import make_pool
from common.logging_setup import setup_logging
from workers.base import parse_event, run

log = setup_logging("audit")
INSERTED = Counter("audit_rows_inserted_total", "Rows inserted into audit_log")
DUPLICATES = Counter("audit_duplicates_total", "Redelivered events already in audit_log")
pool = make_pool()


async def setup():
    await pool.open(wait=False)


async def handle(message):
    event = parse_event(message)
    async with pool.connection() as conn:
        cur = await conn.execute(
            """INSERT INTO audit_log (transaction_id, decision, mode, model_version, score, features)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (transaction_id) DO NOTHING""",
            (event["transaction_id"], event["decision"], event["mode"],
             event.get("model_version"), event.get("score"), Jsonb(event["features"])))
    (INSERTED if cur.rowcount else DUPLICATES).inc()


if __name__ == "__main__":
    run("q.audit", handle, setup)
