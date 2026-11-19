"""Case service: q.cases -> cases table, with SHAP computed off the event loop."""
import asyncio
import math
import threading

import numpy as np
import shap
from prometheus_client import Counter, Gauge
from psycopg.types.json import Jsonb

from common import model_store
from common.config import FEATURES
from common.db import make_pool
from common.logging_setup import setup_logging
from workers.base import parse_event, run

log = setup_logging("case_service")
CREATED = Counter("cases_created_total", "Cases created from review/block events")
PENDING = Gauge("cases_pending", "Cases waiting for an analyst verdict")
pool = make_pool()
_explainers: dict[str, shap.TreeExplainer] = {}
_explainers_lock = threading.Lock()  # one download/load per version, even with concurrent threads


async def refresh_pending():
    while True:
        try:
            async with pool.connection() as conn:
                row = await (await conn.execute(
                    "SELECT count(*) FROM cases WHERE status = 'pending'")).fetchone()
            PENDING.set(row[0])
        except Exception as exc:
            log.warning("pending count failed: %s", exc)
        await asyncio.sleep(5)


async def setup():
    await pool.open(wait=False)
    asyncio.create_task(refresh_pending())


def explainer_for(version: str) -> shap.TreeExplainer:
    with _explainers_lock:
        if version not in _explainers:
            booster = model_store.load_version(int(version.lstrip("v")))
            _explainers[version] = shap.TreeExplainer(booster)
        return _explainers[version]


def compute_shap(version: str, features: dict) -> dict:
    row = np.array([[features[name] for name in FEATURES]], dtype=np.float32)
    explainer = explainer_for(version)
    values = explainer.shap_values(row)[0]
    return {"base_value": float(np.ravel(explainer.expected_value)[0]),
            "values": {name: float(v) for name, v in zip(FEATURES, values)}}


async def handle(message):
    event = parse_event(message)
    tx = event["transaction_id"]
    async with pool.connection() as conn:
        created = await (await conn.execute(
            "INSERT INTO cases (transaction_id) VALUES (%s) ON CONFLICT DO NOTHING RETURNING id",
            (tx,))).fetchone()
    if created:
        CREATED.inc()
    version = event.get("model_version")
    features = event["features"]
    if version and all(features.get(n) is not None and math.isfinite(features[n]) for n in FEATURES):
        try:
            shap_json = await asyncio.to_thread(compute_shap, version, features)
        except Exception as exc:  # the case exists; SHAP is best-effort
            log.warning("shap failed tx=%s: %s", tx, exc)
            return
        async with pool.connection() as conn:
            await conn.execute("UPDATE cases SET shap = %s WHERE transaction_id = %s",
                               (Jsonb(shap_json), tx))


if __name__ == "__main__":
    run("q.cases", handle, setup, prefetch=5)
