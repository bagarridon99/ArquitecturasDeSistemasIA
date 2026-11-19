"""Anomaly worker: q.anomaly -> IsolationForest (trained on the train split) flags outliers."""
import math
import time

import joblib
import numpy as np
import redis.asyncio as aioredis
from prometheus_client import Counter

from common.config import CHAMPION_DIR, FEATURES, REDIS_URL
from common.logging_setup import setup_logging
from workers.base import parse_event, run

log = setup_logging("anomaly")
PROCESSED = Counter("anomaly_events_processed_total", "Events scored by the anomaly detector")
FLAGGED = Counter("anomalies_flagged_total", "Events flagged as anomalies")
while not (CHAMPION_DIR / "iforest.joblib").exists():   # fresh clone: wait for `make train`
    log.info("no trained anomaly detector yet (run `make train`); retrying in 5 s")
    time.sleep(5)
bundle = joblib.load(CHAMPION_DIR / "iforest.joblib")
detector, threshold = bundle["model"], bundle["threshold"]
client = aioredis.Redis.from_url(REDIS_URL)


async def handle(message):
    event = parse_event(message)
    values = [event["features"].get(name) for name in FEATURES]
    if any(v is None or not math.isfinite(v) for v in values):
        return  # invalid features were already decided by rules; nothing to score
    anomaly_score = float(detector.score_samples(np.array([values], dtype=np.float32))[0])
    PROCESSED.inc()
    if anomaly_score < threshold:
        FLAGGED.inc()
        await client.set(f"anomaly:{event['transaction_id']}", anomaly_score, ex=86400)
        log.info("anomaly tx=%s score=%.4f", event["transaction_id"], anomaly_score)


if __name__ == "__main__":
    run("q.anomaly", handle)
