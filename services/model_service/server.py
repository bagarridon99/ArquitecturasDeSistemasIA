"""gRPC inference server: python -m model_service.server"""
import math
import threading
import time
import zlib
from concurrent import futures

import grpc
import numpy as np
import redis
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from prometheus_client import Gauge, Histogram, start_http_server

from common import model_store
from common.config import (
    ALIAS_CANDIDATE, ALIAS_CHAMPION, FEATURES, FLAG_CANARY_PCT, FLAG_CANDIDATE_DELAY_MS,
    FLAG_INJECT_LATENCY_MS, FLAG_INJECT_NAN, REDIS_URL,
)
from common.logging_setup import setup_logging
from fraude.v1 import fraude_pb2, fraude_pb2_grpc

log = setup_logging("model_service")

INFERENCE_MS = Histogram(
    "model_inference_ms", "Model inference time per request (ms)",
    buckets=(0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 15, 25, 50, 100, 250, 500))
ACTIVE_VERSION = Gauge("model_active_version", "1 for the champion version being served", ["version"])

POLL_SECONDS = 1.0
RELOAD_EVERY_POLLS = 5


class Slot:
    def __init__(self, booster, version: str):
        self.booster = booster
        self.version = version


class Router:
    """Holds champion/candidate models and the runtime flags read from Redis."""

    def __init__(self):
        self.champion: Slot | None = None
        self.candidate: Slot | None = None
        self.canary_pct = 0
        self.inject_latency_ms = 0.0
        self.inject_nan = False
        self.candidate_delay_ms = 0.0
        self._redis = redis.Redis.from_url(REDIS_URL, socket_timeout=1)

    def select(self, transaction_id: str) -> tuple[Slot, bool]:
        cand = self.candidate
        if cand is not None and zlib.crc32(transaction_id.encode()) % 100 < self.canary_pct:
            return cand, True
        return self.champion, False

    def refresh_flags(self):
        try:
            vals = self._redis.mget(FLAG_CANARY_PCT, FLAG_INJECT_LATENCY_MS,
                                    FLAG_INJECT_NAN, FLAG_CANDIDATE_DELAY_MS)
        except redis.RedisError:
            return
        self.canary_pct = int(vals[0] or 0)
        self.inject_latency_ms = float(vals[1] or 0)
        self.inject_nan = vals[2] in (b"1", b"true")
        self.candidate_delay_ms = float(vals[3] or 0)

    def refresh_models(self):
        champ = model_store.alias_version(ALIAS_CHAMPION)
        if champ is not None and (self.champion is None or self.champion.version != f"v{champ}"):
            try:
                self._set_champion(Slot(model_store.load_version(champ), f"v{champ}"))
            except Exception as exc:
                log.error("could not load champion v%s: %s", champ, exc)
        cand = model_store.alias_version(ALIAS_CANDIDATE)
        if cand is None:
            self.candidate = None
        elif self.candidate is None or self.candidate.version != f"v{cand}":
            try:
                self.candidate = Slot(model_store.load_version(cand), f"v{cand}")
                log.info("candidate v%s loaded", cand)
            except Exception as exc:
                log.error("could not load candidate v%s: %s", cand, exc)

    def _set_champion(self, slot: Slot):
        self.champion = slot
        ACTIVE_VERSION.clear()
        ACTIVE_VERSION.labels(version=slot.version).set(1)
        log.info("champion is now %s", slot.version)

    def load_initial(self):
        """Prefer MLflow; if it is unreachable use models/champion/. With no model at all
        (fresh clone before `make train`) wait for the first one instead of crashing."""
        while self.champion is None:
            self.refresh_models()
            if self.champion is not None:
                break
            try:
                booster, version = model_store.load_local_champion()
                self._set_champion(Slot(booster, version))
                log.warning("MLflow unavailable: serving local champion %s", version)
            except FileNotFoundError:
                log.info("no trained model yet (run `make train`); retrying in 5 s")
                time.sleep(5)

    def watch(self):
        n = 0
        while True:
            time.sleep(POLL_SECONDS)
            self.refresh_flags()
            n += 1
            if n % RELOAD_EVERY_POLLS == 0:
                try:
                    self.refresh_models()
                except Exception as exc:
                    log.warning("model refresh failed: %s", exc)


class ModelInference(fraude_pb2_grpc.ModelInferenceServicer):
    def __init__(self, router: Router):
        self.router = router

    def Predict(self, request, context):
        feats = request.features
        if any(name not in feats for name in FEATURES):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "missing features")
        row = np.array([[feats[name] for name in FEATURES]], dtype=np.float32)
        slot, is_candidate = self.router.select(request.transaction_id)
        t0 = time.perf_counter()
        delay = self.router.inject_latency_ms + (self.router.candidate_delay_ms if is_candidate else 0)
        if delay:
            time.sleep(delay / 1000)
        score = float(slot.booster.inplace_predict(row)[0])
        if self.router.inject_nan:
            score = math.nan
        ms = (time.perf_counter() - t0) * 1000
        INFERENCE_MS.observe(ms)
        return fraude_pb2.ScoringResponse(
            transaction_id=request.transaction_id, score=score,
            model_version=slot.version, inference_ms=ms)


def main():
    router = Router()
    router.refresh_flags()
    router.load_initial()
    threading.Thread(target=router.watch, daemon=True).start()
    start_http_server(9100)

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=32))
    fraude_pb2_grpc.add_ModelInferenceServicer_to_server(ModelInference(router), server)
    health_servicer = health.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
    health_servicer.set("", health_pb2.HealthCheckResponse.SERVING)
    server.add_insecure_port("[::]:50051")
    server.start()
    log.info("model service ready, champion %s", router.champion.version)
    server.wait_for_termination()


if __name__ == "__main__":
    main()
