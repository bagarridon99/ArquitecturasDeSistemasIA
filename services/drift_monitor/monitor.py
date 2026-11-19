"""Drift monitor: PSI, retraining, gate, human approval, canary and rollback.

  python -m drift_monitor.monitor

Every transition is written to the model_events table. The monitor keeps its state
machine in Redis (drift:state) so it can resume after a restart.
"""
import json
import math
import os
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
import redis
from prometheus_client import Gauge, start_http_server
from psycopg.types.json import Jsonb
from sklearn.model_selection import train_test_split

from common import model_store
from common.config import (
    ALERT_FALLBACK_RATIO, ALIAS_CANDIDATE, ALIAS_CHAMPION, CANARY_PCT, CANARY_ROLLBACK_P99_S,
    DATA_DIR, DATABASE_URL, FEATURES, FLAG_CANARY_PCT, FLAG_CANDIDATE_DELAY_MS,
    FLAG_FORCE_BAD_CANDIDATE, FLAG_RETRAIN_PAUSED, KEY_DRIFT_STATE, KEY_PROMOTE_DECISION, PROMETHEUS_URL,
    PSI_THRESHOLD, REDIS_URL, RETRAIN_MIN_HOURS, RETRAIN_MIN_LABELS, SEED, SHADOW_P99_MAX_MS,
)
from common.logging_setup import setup_logging
from trainer import core
from trainer.reference import build_reference, psi_all

log = setup_logging("drift_monitor")

INTERVAL_S = float(os.environ.get("DRIFT_INTERVAL_SECONDS", 15))
WINDOW_MIN = float(os.environ.get("DRIFT_WINDOW_MINUTES", 5))
MIN_SAMPLES = int(os.environ.get("DRIFT_MIN_SAMPLES", 200))
CANARY_MIN = float(os.environ.get("CANARY_MINUTES", 3))
AUTO_APPROVE = os.environ.get("AUTO_APPROVE", "false").lower() == "true"
FORCE_BAD_ENV = os.environ.get("FORCE_BAD_CANDIDATE", "false").lower() == "true"
BAD_CANDIDATE_DELAY_MS = 300     # injected while the canary runs (> the 60 ms gRPC timeout)
CANARY_WARMUP_S = 20             # do not judge the canary before metrics have moved
CANARY_MIN_HEALTHY_CHECKS = 3
RECENT_DAYS = 7
MAX_RECENT_ROWS = 100_000

PSI_GAUGE = Gauge("feature_psi", "Population stability index per feature", ["feature"])
PSI_MAX = Gauge("drift_psi_max", "Largest PSI across features")
BLOCK_RATIO = Gauge("block_rate_ratio_7d", "Recent block rate / block rate of the previous 7 days")
CANARY_RATIO = Gauge("canary_traffic_ratio", "Fraction of traffic routed to the candidate")

redis_client = redis.Redis.from_url(REDIS_URL)
_original: dict = {}
_references: dict[int, dict] = {}


# ------------------------------------------------------------------ helpers
def db():
    return psycopg.connect(DATABASE_URL, autocommit=True)


def log_event(event: str, from_version=None, to_version=None, **detail) -> None:
    detail = json.loads(json.dumps(detail, default=float))
    with db() as conn:
        conn.execute(
            "INSERT INTO model_events (event, from_version, to_version, detail) VALUES (%s, %s, %s, %s)",
            (event, from_version, to_version, Jsonb(detail)))
    log.info("event=%s from=%s to=%s %s", event, from_version, to_version, detail)


def load_state() -> dict:
    raw = redis_client.get(KEY_DRIFT_STATE)
    return json.loads(raw) if raw else {"state": "idle"}


def save_state(state: dict) -> None:
    redis_client.set(KEY_DRIFT_STATE, json.dumps(state))


def prom(query: str):
    """Instant Prometheus query; None when there is no data or the value is NaN."""
    url = f"{PROMETHEUS_URL}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    try:
        result = json.load(urllib.request.urlopen(url, timeout=5))["data"]["result"]
    except Exception as exc:
        log.warning("prometheus query failed: %s", exc)
        return None
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) else value


def reference_for(version: int) -> dict:
    if version not in _references:
        _references[version] = model_store.load_reference(version)
    return _references[version]


# ------------------------------------------------------------------ drift metrics
def window_matrix() -> np.ndarray:
    with db() as conn:
        rows = conn.execute(
            """SELECT features FROM audit_log
                WHERE created_at > now() - %s * interval '1 minute'
                ORDER BY created_at DESC LIMIT 5000""", (WINDOW_MIN,)).fetchall()
    data = [[f.get(name) for name in FEATURES] for (f,) in rows]
    matrix = np.array(data, dtype=float) if data else np.empty((0, len(FEATURES)))
    return matrix[~np.isnan(matrix).any(axis=1)] if len(matrix) else matrix


def publish_psi(champion: int) -> float:
    X = window_matrix()
    if len(X) < MIN_SAMPLES:
        values = {name: 0.0 for name in FEATURES}   # not enough traffic to judge
    else:
        values = psi_all(X, FEATURES, reference_for(champion))
    for name, value in values.items():
        PSI_GAUGE.labels(feature=name).set(value)
    top = max(values.values())
    PSI_MAX.set(top)
    return top


def publish_block_ratio() -> None:
    with db() as conn:
        recent = conn.execute(
            """SELECT count(*) FILTER (WHERE decision = 'block'), count(*) FROM audit_log
                WHERE created_at > now() - %s * interval '1 minute'""", (WINDOW_MIN,)).fetchone()
        base = conn.execute(
            """SELECT count(*) FILTER (WHERE decision = 'block'), count(*) FROM audit_log
                WHERE created_at > now() - interval '7 days'
                  AND created_at <= now() - %s * interval '1 minute'""", (WINDOW_MIN,)).fetchone()
    if recent[1] < MIN_SAMPLES or base[1] < MIN_SAMPLES or base[0] == 0:
        BLOCK_RATIO.set(1.0)
        return
    BLOCK_RATIO.set((recent[0] / recent[1]) / (base[0] / base[1]))


# ------------------------------------------------------------------ retraining
def original_split():
    if not _original:
        train, val, _ = core.split_dataset(core.load_dataset(DATA_DIR / "creditcard.csv"))
        _original["train"], _original["val"] = train, val
    return _original["train"], _original["val"]


def labels_since(last_retrain) -> int:
    with db() as conn:
        if last_retrain is None:
            return conn.execute("SELECT count(*) FROM labels").fetchone()[0]
        return conn.execute("SELECT count(*) FROM labels WHERE created_at > %s", (last_retrain,)).fetchone()[0]


def last_retrain_time():
    with db() as conn:
        row = conn.execute(
            "SELECT max(created_at) FROM model_events WHERE event = 'retrain_started'").fetchone()
    return row[0]


def hours_since(moment) -> float:
    if moment is None:
        return math.inf
    with db() as conn:
        return conn.execute("SELECT extract(epoch FROM now() - %s) / 3600", (moment,)).fetchone()[0]


def recent_labeled() -> pd.DataFrame:
    """Recent production rows that already have a real label (simulator or verdicts)."""
    with db() as conn:
        rows = conn.execute(
            """SELECT a.features, bool_or(l.is_fraud) FROM audit_log a
                 JOIN labels l USING (transaction_id)
                WHERE a.created_at > now() - %s * interval '1 day'
                GROUP BY a.id ORDER BY a.id DESC LIMIT %s""", (RECENT_DAYS, MAX_RECENT_ROWS)).fetchall()
    records = [{**{n: f.get(n) for n in FEATURES}, "Class": int(is_fraud)} for f, is_fraud in rows]
    df = pd.DataFrame(records, columns=FEATURES + ["Class"])
    return df.dropna().reset_index(drop=True)


def split_recent(recent: pd.DataFrame):
    """train 60 % / val 15 % / holdout 25 % (stratified when there are enough frauds)."""
    def split(df, test_size):
        strat = df["Class"] if df["Class"].sum() >= 4 and (df["Class"] == 0).sum() >= 4 else None
        return train_test_split(df, test_size=test_size, stratify=strat, random_state=SEED)

    rest, holdout = split(recent, 0.25)
    train, val = split(rest, 0.2)
    return train, val, holdout


def shadow_p99_ms(booster, X: np.ndarray) -> float:
    """p99 of single-row predictions on recent traffic (candidate in shadow)."""
    booster.set_param({"nthread": 1})
    times = []
    for row in X[:1000]:
        started = time.perf_counter()
        core.predict(booster, row[None, :])
        times.append((time.perf_counter() - started) * 1000)
    return float(np.percentile(times, 99))


def train_candidate(champion: int, psi_max: float, force_bad: bool) -> dict | None:
    """Train, register as 'candidate' and apply the gate. Returns the new state or None."""
    orig_train, orig_val = original_split()
    recent = recent_labeled()
    if len(recent) < 50:
        log_event("retrain_aborted", f"v{champion}", reason="not enough recent labeled rows", rows=len(recent))
        return None
    r_train, r_val, holdout = split_recent(recent)
    train = pd.concat([orig_train, r_train], ignore_index=True)
    val = pd.concat([orig_val, r_val], ignore_index=True)
    booster, params = core.fit(train, val)

    Xh, yh = core.xy(holdout)
    champion_booster = model_store.load_version(champion)
    champ_metrics = core.evaluate(yh, core.predict(champion_booster, Xh)) if yh.sum() >= 3 else None
    cand_metrics = core.evaluate(yh, core.predict(booster, Xh)) if yh.sum() >= 3 else None
    p99 = shadow_p99_ms(booster, Xh)

    # The new reference is the recent production distribution the candidate adapted to.
    reference = build_reference(core.xy(recent)[0], FEATURES)
    ref_path = Path(tempfile.mkdtemp()) / "reference.json"
    ref_path.write_text(json.dumps(reference))
    version = core.register(
        booster, ALIAS_CANDIDATE, params,
        {"holdout": cand_metrics or {}, "champion_holdout": champ_metrics or {}, "shadow_p99_ms": p99},
        [ref_path], run_name=f"candidate-from-v{champion}")
    _references[version] = reference

    checks = {
        "auc_pr_better": bool(cand_metrics and cand_metrics["auc_pr"] > champ_metrics["auc_pr"]),
        "recall_at_1pct_fpr_not_worse": bool(
            cand_metrics and cand_metrics["recall_at_1pct_fpr"] >= champ_metrics["recall_at_1pct_fpr"]),
        "shadow_p99_ok": p99 <= SHADOW_P99_MAX_MS,
    }
    detail = {
        "checks": checks, "shadow_p99_ms": p99, "holdout_rows": len(holdout),
        "holdout_frauds": int(yh.sum()), "recent_rows": len(recent), "psi_max": psi_max,
        "candidate": {k: cand_metrics[k] for k in ("auc_pr", "recall_at_1pct_fpr")} if cand_metrics else None,
        "champion": {k: champ_metrics[k] for k in ("auc_pr", "recall_at_1pct_fpr")} if champ_metrics else None,
    }
    if all(checks.values()):
        log_event("gate_passed", f"v{champion}", f"v{version}", **detail)
    elif force_bad:
        log_event("gate_bypassed", f"v{champion}", f"v{version}",
                  reason="FORCE_BAD_CANDIDATE: degraded candidate injected to test the rollback", **detail)
    else:
        log_event("gate_failed", f"v{champion}", f"v{version}", **detail)
        model_store.delete_alias(ALIAS_CANDIDATE)
        return None
    return {"state": "awaiting_approval", "champion": champion, "candidate": version,
            "force_bad": force_bad}


# ------------------------------------------------------------------ canary
def error_ratio() -> tuple[float | None, float | None]:
    """(fallback + 5xx) share of requests, and the request rate, over the last 30 s."""
    rate = prom('sum(rate(scoring_requests_total[30s]))')
    errors = prom('(sum(rate(scoring_fallback_total[30s])) or vector(0))'
                  ' + (sum(rate(scoring_requests_total{status=~"5.."}[30s])) or vector(0))')
    if not rate:
        return None, rate
    return (errors or 0.0) / rate, rate


def start_canary(state: dict) -> dict:
    baseline, _ = error_ratio()
    redis_client.set(FLAG_CANARY_PCT, CANARY_PCT)
    if state.get("force_bad"):
        redis_client.set(FLAG_CANDIDATE_DELAY_MS, BAD_CANDIDATE_DELAY_MS)
    CANARY_RATIO.set(CANARY_PCT / 100)
    log_event("canary_started", f"v{state['champion']}", f"v{state['candidate']}",
              canary_pct=CANARY_PCT, baseline_error_ratio=baseline or 0.0)
    return {**state, "state": "canary", "started": time.time(), "baseline_error": baseline or 0.0,
            "healthy_checks": 0}


def end_canary() -> None:
    redis_client.set(FLAG_CANARY_PCT, 0)
    redis_client.delete(FLAG_CANDIDATE_DELAY_MS)
    CANARY_RATIO.set(0)


def rollback(state: dict, reason: str, **detail) -> dict:
    end_canary()
    model_store.delete_alias(ALIAS_CANDIDATE)
    log_event("rollback", f"v{state['candidate']}", f"v{state['champion']}", reason=reason, **detail)
    return {"state": "idle"}


def promote(state: dict) -> dict:
    model_store.set_alias(ALIAS_CHAMPION, state["candidate"])
    model_store.delete_alias(ALIAS_CANDIDATE)
    end_canary()
    log_event("promoted", f"v{state['champion']}", f"v{state['candidate']}",
              reason="canary healthy for the whole observation window")
    return {"state": "idle"}


def canary_step(state: dict) -> dict:
    elapsed = time.time() - state["started"]
    if elapsed < CANARY_WARMUP_S:
        return state
    p99 = prom('histogram_quantile(0.99, sum by (le) (rate(scoring_request_duration_seconds_bucket[30s])))')
    ratio, rate = error_ratio()
    if rate and rate >= 1:
        if p99 is not None and p99 > CANARY_ROLLBACK_P99_S:
            return rollback(state, "p99 above 180 ms", p99_s=p99, error_ratio=ratio)
        if ratio is not None and ratio > state["baseline_error"] + ALERT_FALLBACK_RATIO:
            return rollback(state, "errors increased", error_ratio=ratio,
                            baseline=state["baseline_error"], p99_s=p99)
        state["healthy_checks"] += 1
    if elapsed >= CANARY_MIN * 60 and state["healthy_checks"] >= CANARY_MIN_HEALTHY_CHECKS:
        return promote(state)
    if elapsed >= 3 * CANARY_MIN * 60:
        return rollback(state, "not enough traffic to judge the canary")
    return state


# ------------------------------------------------------------------ state machine
def step() -> None:
    champion = model_store.alias_version(ALIAS_CHAMPION)
    if champion is None:
        log.warning("no champion alias yet")
        return
    psi_max = publish_psi(champion)
    publish_block_ratio()
    state = load_state()

    if state["state"] == "idle":
        last = last_retrain_time()
        labels, hours = labels_since(last), hours_since(last)
        due = psi_max > PSI_THRESHOLD and labels >= RETRAIN_MIN_LABELS and hours >= RETRAIN_MIN_HOURS
        if not due or redis_client.get(FLAG_RETRAIN_PAUSED):
            return
        force_bad = FORCE_BAD_ENV or redis_client.get(FLAG_FORCE_BAD_CANDIDATE) in (b"1", b"true")
        log_event("retrain_started", f"v{champion}", psi_max=psi_max, new_labels=labels,
                  hours_since_last=None if math.isinf(hours) else hours, force_bad=force_bad)
        state = train_candidate(champion, psi_max, force_bad) or {"state": "idle"}
        redis_client.delete(KEY_PROMOTE_DECISION)
        if state["state"] == "awaiting_approval":
            log_event("awaiting_approval", f"v{champion}", f"v{state['candidate']}", auto=AUTO_APPROVE)
        save_state(state)

    if state["state"] == "awaiting_approval":
        decision = "approve" if AUTO_APPROVE else (redis_client.get(KEY_PROMOTE_DECISION) or b"").decode()
        if decision == "approve":
            log_event("approved", f"v{state['champion']}", f"v{state['candidate']}",
                      by="AUTO_APPROVE" if AUTO_APPROVE else "supervisor")
            state = start_canary(state)
        elif decision == "reject":
            model_store.delete_alias(ALIAS_CANDIDATE)
            log_event("rejected", f"v{state['champion']}", f"v{state['candidate']}", by="supervisor")
            state = {"state": "idle"}
        redis_client.delete(KEY_PROMOTE_DECISION)
        save_state(state)
        return

    if state["state"] == "canary":
        save_state(canary_step(state))


def main():
    start_http_server(9100)
    CANARY_RATIO.set(0)
    log.info("drift monitor started (interval %ss, window %s min)", INTERVAL_S, WINDOW_MIN)
    while True:
        try:
            step()
        except Exception as exc:
            log.exception("step failed: %s", exc)
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    main()
