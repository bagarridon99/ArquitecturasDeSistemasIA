"""Benchmark the gRPC model service: 1,000 sequential calls + score parity.

Run: docker compose --profile tools run --rm bench
"""
import json
import time

import grpc
import numpy as np
import pandas as pd

from common.config import CHAMPION_DIR, FEATURES, INFERENCE_P99_MAX_MS, MODEL_SERVICE_ADDR, RESULTS_DIR, SEED
from common.model_store import load_local_champion
from fraude.v1 import fraude_pb2, fraude_pb2_grpc

N_CALLS = 1000
WARMUP = 50


def pct(values, q):
    return float(np.percentile(values, q))


def main():
    df = pd.read_parquet(RESULTS_DIR / "test_split.parquet")
    sample = df.sample(n=N_CALLS + WARMUP, random_state=SEED).reset_index(drop=True)
    booster, local_version = load_local_champion()
    local = booster.inplace_predict(sample[FEATURES].to_numpy(dtype=np.float32))

    channel = grpc.insecure_channel(MODEL_SERVICE_ADDR)
    stub = fraude_pb2_grpc.ModelInferenceStub(channel)
    grpc.channel_ready_future(channel).result(timeout=30)

    inference_ms, roundtrip_ms, diffs, versions = [], [], [], set()
    for i, row in sample.iterrows():
        req = fraude_pb2.ScoringRequest(
            transaction_id=f"bench-{i}", card_token="tok_bench", customer_ref="cust_bench",
            amount_clp=int(round(row["Amount"] * 1000)), channel=fraude_pb2.CHANNEL_POS,
            merchant_mcc="5411", event_ts_ms=int(time.time() * 1000),
            features={name: float(row[name]) for name in FEATURES})
        t0 = time.perf_counter()
        resp = stub.Predict(req, timeout=1.0)
        rt = (time.perf_counter() - t0) * 1000
        if i < WARMUP:
            continue
        inference_ms.append(resp.inference_ms)
        roundtrip_ms.append(rt)
        diffs.append(abs(resp.score - float(local[i])))
        versions.add(resp.model_version)

    result = {
        "calls": N_CALLS,
        "model_versions_seen": sorted(versions),
        "local_champion_version": local_version,
        "inference_ms": {"p50": pct(inference_ms, 50), "p95": pct(inference_ms, 95),
                         "p99": pct(inference_ms, 99), "max": float(max(inference_ms))},
        "roundtrip_ms": {"p50": pct(roundtrip_ms, 50), "p95": pct(roundtrip_ms, 95),
                         "p99": pct(roundtrip_ms, 99), "max": float(max(roundtrip_ms))},
        "score_parity_max_abs_diff": float(max(diffs)),
        "goal_inference_p99_ms": INFERENCE_P99_MAX_MS,
    }
    result["inference_p99_ok"] = result["inference_ms"]["p99"] <= INFERENCE_P99_MAX_MS
    result["parity_ok"] = result["score_parity_max_abs_diff"] <= 1e-6
    (RESULTS_DIR / "grpc_bench.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["inference_p99_ok"] and result["parity_ok"] else 1)


if __name__ == "__main__":
    main()
