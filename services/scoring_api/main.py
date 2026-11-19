"""Scoring API: uvicorn scoring_api.main:app"""
import asyncio
import json
import logging
import math
import time
from contextlib import asynccontextmanager

import grpc
import redis
import redis.asyncio as aioredis
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from grpc_health.v1 import health_pb2, health_pb2_grpc
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from common import feature_store
from common.config import (
    FLAG_PANIC, GLOBAL_DEADLINE_S, GRPC_TIMEOUT_S, IDEMPOTENCY_TTL_S, KEY_DRIFT_STATE,
    KEY_PROMOTE_DECISION, MAX_BODY_BYTES, MODEL_SERVICE_ADDR, REDIS_URL,
)
from common.events import build_event, encode, routing_key
from common.logging_setup import setup_logging
from common.db import make_pool
from common.mq import Publisher
from fraude.v1 import fraude_pb2, fraude_pb2_grpc
from scoring_api import cases, metrics
from scoring_api.auth import Principal, require
from scoring_api.breaker import DENIED, CircuitBreaker
from scoring_api.decision import (
    decision_by_rules, decision_from_score, features_valid, model_response_coherent,
)
from scoring_api.schemas import PanicRequest, PromoteRequest, ScoreRequest, ScoreResponse

log = setup_logging("scoring_api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = aioredis.Redis.from_url(
        REDIS_URL, socket_timeout=0.2, socket_connect_timeout=1, max_connections=256)
    app.state.channel = grpc.aio.insecure_channel(MODEL_SERVICE_ADDR, options=[
        ("grpc.dns_min_time_between_resolutions_ms", 1000),
        ("grpc.initial_reconnect_backoff_ms", 200),
        ("grpc.max_reconnect_backoff_ms", 1000),
    ])
    app.state.stub = fraude_pb2_grpc.ModelInferenceStub(app.state.channel)
    app.state.breaker = CircuitBreaker()
    app.state.publisher = Publisher()
    await app.state.publisher.start()
    app.state.db = make_pool()
    await app.state.db.open(wait=False)
    metrics.BREAKER_STATE.set(0)
    yield
    await app.state.db.close()
    await app.state.publisher.close()
    await app.state.channel.close()
    await app.state.redis.aclose()


app = FastAPI(title="Escudo Digital - Scoring API", version="1.0.0", lifespan=lifespan)


class ScoreMetricsMiddleware:
    """Pure ASGI middleware: body-size limit and request counter for /v1/score."""

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/v1/score":
            return await self.inner(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        if length and int(length) > MAX_BODY_BYTES:
            metrics.REQUESTS.labels("none", "none", "413").inc()
            return await JSONResponse({"detail": "payload too large"}, status_code=413)(
                scope, receive, send)
        status = {"code": 500}

        async def capture(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.inner(scope, receive, capture)
        finally:
            state = scope.get("state", {})
            metrics.REQUESTS.labels(
                state.get("decision", "none"), state.get("mode", "none"), str(status["code"])).inc()


app.add_middleware(ScoreMetricsMiddleware)
app.include_router(cases.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    """422 without echoing the input (it may contain a card number) and without logging it."""
    detail = [{"loc": list(e["loc"][:2]), "type": e["type"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})


async def call_model(stub, req: ScoreRequest):
    started = time.perf_counter()
    try:
        return await stub.Predict(fraude_pb2.ScoringRequest(
            transaction_id=req.transaction_id, card_token=req.card_token,
            customer_ref=req.customer_ref, amount_clp=req.amount_clp,
            channel=getattr(fraude_pb2, f"CHANNEL_{req.channel.value}"),
            merchant_mcc=req.merchant_mcc, event_ts_ms=req.event_ts_ms,
            features=req.features), timeout=GRPC_TIMEOUT_S)
    finally:
        metrics.GRPC_CALL.observe(time.perf_counter() - started)


@app.post("/v1/score", response_model=ScoreResponse)
async def score(req: ScoreRequest, request: Request,
                _: Principal = Depends(require("core"))):
    started = time.perf_counter()
    st = request.app.state
    now_ms = int(time.time() * 1000)
    amount = req.features["Amount"]
    if not math.isfinite(amount):
        amount = req.amount_clp / 1000
    idem_key = f"idem:{req.transaction_id}"

    # 1) One Redis round trip: idempotency record, panic flag and 5-minute window.
    panic, sum_5m, cnt_5m = False, 0.0, 0
    lookup_started = time.perf_counter()
    try:
        async with st.redis.pipeline(transaction=False) as pipe:
            pipe.get(idem_key)
            pipe.get(FLAG_PANIC)
            feature_store.queue_window_read(pipe, req.customer_ref, now_ms)
            cached, panic_raw, _trim, members = await asyncio.wait_for(pipe.execute(), 0.05)
        if cached:
            body = json.loads(cached)
            request.state.decision, request.state.mode = body["decision"], body["mode"]
            return body
        panic = panic_raw in (b"1", b"true")
        sum_5m, cnt_5m = feature_store.aggregate(members)
    except (redis.RedisError, asyncio.TimeoutError, OSError) as exc:
        log.warning("redis lookup failed: %s", type(exc).__name__)
    finally:
        metrics.REDIS_LOOKUP.observe(time.perf_counter() - lookup_started)

    # 2) Model, or rules when the model cannot be trusted.
    reason, model_score, model_version = None, None, None
    if panic:
        reason = "panic"
    elif not features_valid(req.features):
        reason = "invalid_features"
    else:
        permit = st.breaker.allow()
        metrics.BREAKER_STATE.set(st.breaker.state)
        if permit == DENIED:
            reason = "breaker_open"
        else:
            remaining = max(GLOBAL_DEADLINE_S - (time.perf_counter() - started), 0.001)
            try:
                resp = await asyncio.wait_for(call_model(st.stub, req), timeout=remaining)
                if model_response_coherent(resp.score, resp.model_version):
                    st.breaker.record(True, permit)
                    model_score, model_version = resp.score, resp.model_version
                else:
                    st.breaker.record(False, permit)
                    reason = "incoherent"
            except asyncio.TimeoutError:
                st.breaker.record(False, permit)
                reason = "timeout"
            except grpc.aio.AioRpcError as exc:
                st.breaker.record(False, permit)
                reason = "timeout" if exc.code() == grpc.StatusCode.DEADLINE_EXCEEDED else "grpc_error"
            metrics.BREAKER_STATE.set(st.breaker.state)

    if reason is None:
        mode, decision = "model", decision_from_score(model_score)
    else:
        mode, decision = "fallback", decision_by_rules(amount, sum_5m, cnt_5m)
        metrics.FALLBACK.labels(reason).inc()

    # 3) Event with publisher confirms (the score travels only here, for internal use).
    event = build_event(
        transaction_id=req.transaction_id, customer_ref=req.customer_ref,
        card_token=req.card_token, decision=decision, mode=mode, score=model_score,
        model_version=model_version, features=req.features, amount_clp=req.amount_clp,
        event_ts_ms=req.event_ts_ms)
    try:
        await st.publisher.publish(routing_key(decision), encode(event))
        metrics.EVENTS_PUBLISHED.labels(decision).inc()
    except Exception as exc:
        metrics.EVENTS_FAILED.inc()
        log.error("event publish failed tx=%s: %s", req.transaction_id, type(exc).__name__)

    # 4) Online feature update and idempotency record.
    body = {"transaction_id": req.transaction_id, "decision": decision, "mode": mode}
    try:
        async with st.redis.pipeline(transaction=False) as pipe:
            feature_store.queue_add(pipe, req.customer_ref, req.transaction_id, amount,
                                    feature_store.effective_ts(req.event_ts_ms, now_ms))
            pipe.set(idem_key, json.dumps(body), nx=True, ex=IDEMPOTENCY_TTL_S)
            await asyncio.wait_for(pipe.execute(), 0.05)
    except (redis.RedisError, asyncio.TimeoutError, OSError) as exc:
        log.warning("redis update failed: %s", type(exc).__name__)

    request.state.decision, request.state.mode = decision, mode
    metrics.REQUEST_DURATION.labels(mode).observe(time.perf_counter() - started)
    return body


@app.post("/v1/admin/panic")
async def panic(body: PanicRequest, request: Request,
                _: Principal = Depends(require("supervisor"))):
    """Panic flag: forces every decision through the rules."""
    redis_client = request.app.state.redis
    if body.enabled:
        await redis_client.set(FLAG_PANIC, "1")
    else:
        await redis_client.delete(FLAG_PANIC)
    return {"enabled": body.enabled}


@app.post("/v1/admin/promote")
async def promote(body: PromoteRequest, request: Request,
                  _: Principal = Depends(require("supervisor"))):
    """Human approval of the candidate model: the drift monitor waits for this decision."""
    redis_client = request.app.state.redis
    raw = await redis_client.get(KEY_DRIFT_STATE)
    if not raw or json.loads(raw).get("state") != "awaiting_approval":
        raise HTTPException(409, "no candidate is waiting for approval")
    decision = "approve" if body.approve else "reject"
    await redis_client.set(KEY_PROMOTE_DECISION, decision, ex=3600)
    return {"decision": decision}


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(request: Request):
    st = request.app.state
    checks = {}
    try:
        checks["redis"] = bool(await asyncio.wait_for(st.redis.ping(), 1))
    except Exception:
        checks["redis"] = False
    checks["rabbitmq"] = st.publisher.is_open
    try:
        health = await health_pb2_grpc.HealthStub(st.channel).Check(
            health_pb2.HealthCheckRequest(service=""), timeout=1)
        checks["grpc"] = health.status == health_pb2.HealthCheckResponse.SERVING
    except Exception:
        checks["grpc"] = False
    ready = all(checks.values())
    return JSONResponse({"ready": ready, "checks": checks}, status_code=200 if ready else 503)


@app.get("/metrics")
async def prometheus_metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
