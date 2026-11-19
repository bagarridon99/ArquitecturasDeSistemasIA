"""Transaction simulator: replays the test split against the gateway and writes labels.

  python -m simulator.simulate --tps 50 --duration 120 [--fraud-boost 20] [--drift 1.5]
"""
import argparse
import asyncio
import json
import time
from collections import Counter

import aiohttp
import numpy as np
import psycopg

from common.config import DATABASE_URL, SEED
from simulator.payloads import apply_drift, build_payload, load_split, new_run_id


def sampling_probabilities(df, fraud_boost: float) -> np.ndarray:
    """Frauds are `fraud_boost` times more likely to be drawn than their natural share."""
    weights = np.where(df["Class"].to_numpy() == 1, fraud_boost, 1.0)
    return weights / weights.sum()


def flush_labels(rows: list[tuple]) -> None:
    if not rows:
        return
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO labels (transaction_id, is_fraud, source) VALUES (%s, %s, 'simulator')
                   ON CONFLICT DO NOTHING""", rows)


async def run(args) -> dict:
    df = apply_drift(load_split(), args.drift)
    rows = df.to_dict("records")
    probs = sampling_probabilities(df, args.fraud_boost)
    rng = np.random.default_rng(SEED if args.seed is None else args.seed)
    run_id = new_run_id()
    headers = {"X-API-Key": args.api_key, "Content-Type": "application/json"}
    results, latencies, pending_labels = Counter(), [], []
    sem = asyncio.Semaphore(args.concurrency)

    async def one(session, n: int, row: dict):
        payload = build_payload(row, f"sim-{run_id}-{n}")
        async with sem:
            started = time.perf_counter()
            try:
                async with session.post(f"{args.url}/v1/score", json=payload, headers=headers) as resp:
                    body = await resp.json()
                    status = resp.status
            except Exception as exc:
                results[f"error:{type(exc).__name__}"] += 1
                return
            latencies.append((time.perf_counter() - started) * 1000)
        if status == 200:
            results[(body["decision"], body["mode"])] += 1
            if args.labels:
                pending_labels.append((payload["transaction_id"], bool(row["Class"])))
        else:
            results[f"http:{status}"] += 1

    connector = aiohttp.TCPConnector(limit=args.concurrency)
    started, sent, tasks = time.monotonic(), 0, []
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=10)) as session:
        while time.monotonic() - started < args.duration:
            target = int((time.monotonic() - started) * args.tps)
            if sent < target:
                picks = rng.choice(len(rows), size=target - sent, p=probs)
                for idx in picks:
                    tasks.append(asyncio.create_task(one(session, sent, rows[idx])))
                    sent += 1
            if args.labels and len(pending_labels) >= 200:
                batch, pending_labels[:] = pending_labels[:], []
                await asyncio.to_thread(flush_labels, batch)
            await asyncio.sleep(0.02)
        await asyncio.gather(*tasks)
    if args.labels:
        await asyncio.to_thread(flush_labels, pending_labels)
    elapsed = time.monotonic() - started
    lat = np.array(latencies) if latencies else np.array([0.0])
    return {
        "run_id": run_id, "sent": sent, "seconds": round(elapsed, 1),
        "achieved_tps": round(sent / elapsed, 1), "drift_sigma": args.drift,
        "fraud_boost": args.fraud_boost,
        "results": {str(k): v for k, v in results.items()},
        "latency_ms": {"p50": float(np.percentile(lat, 50)), "p95": float(np.percentile(lat, 95)),
                       "p99": float(np.percentile(lat, 99))},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tps", type=float, default=10.0)
    ap.add_argument("--duration", type=float, default=60.0, help="seconds")
    ap.add_argument("--fraud-boost", type=float, default=1.0,
                    help="oversampling factor for frauds (1 = natural share)")
    ap.add_argument("--drift", type=float, default=0.0,
                    help="shift ~6 variables by k standard deviations")
    ap.add_argument("--no-labels", dest="labels", action="store_false",
                    help="do not write real labels to PostgreSQL")
    ap.add_argument("--url", default="http://nginx:80")
    ap.add_argument("--api-key", default=__import__("os").environ.get("API_KEY_CORE", ""))
    ap.add_argument("--concurrency", type=int, default=200)
    ap.add_argument("--seed", type=int, default=None)
    summary = asyncio.run(run(ap.parse_args()))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
