"""Locust load test against the gateway. Scenario and rate come from the environment
(set by simulator.run_load): SCENARIO, TARGET_TPS, LOCUST_USERS."""
import itertools
import json
import os
import random

import gevent
from locust import FastHttpUser, constant_throughput, events, task
from locust.runners import MasterRunner, WorkerRunner

from common.config import LOAD_SCENARIOS, LOAD_STEADY_S, LOAD_WARMUP_S, RESULTS_DIR
from simulator.payloads import build_payload, load_split, new_run_id

SCENARIO = os.environ.get("SCENARIO", "nominal")
TARGET_TPS = float(os.environ.get("TARGET_TPS", LOAD_SCENARIOS[SCENARIO]))
USERS = int(os.environ.get("LOCUST_USERS", 1))
API_KEY = os.environ.get("API_KEY_CORE", "")

ROWS = load_split().to_dict("records")
RUN_ID = new_run_id()
COUNTER = itertools.count()
COUNTS = {"model": 0, "fallback": 0}   # this process, since the last report
TOTAL = {"model": 0, "fallback": 0}    # aggregated on the master


class ScoringUser(FastHttpUser):
    host = os.environ.get("TARGET_URL", "http://nginx:80")
    wait_time = constant_throughput(TARGET_TPS / USERS)

    @task
    def score(self):
        # The pid keeps ids unique across Locust worker processes.
        payload = build_payload(random.choice(ROWS), f"lt-{RUN_ID}-p{os.getpid()}-n{next(COUNTER)}")
        with self.client.post("/v1/score", json=payload, headers={"X-API-Key": API_KEY},
                              name="/v1/score", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            try:
                COUNTS[resp.json()["mode"]] += 1
            except (KeyError, ValueError):
                resp.failure("malformed response")


def _reset_counters():
    for counts in (COUNTS, TOTAL):
        counts.update(model=0, fallback=0)


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    """Warm-up: drop the first LOAD_WARMUP_S seconds from the statistics."""
    if isinstance(environment.runner, WorkerRunner):
        return

    def end_warmup():
        environment.stats.reset_all()
        _reset_counters()

    gevent.spawn_later(LOAD_WARMUP_S, end_warmup)


@events.report_to_master.add_listener
def report_to_master(client_id, data):
    data["mode_counts"] = dict(COUNTS)
    COUNTS.update(model=0, fallback=0)


@events.worker_report.add_listener
def worker_report(client_id, data):
    for mode, n in data["mode_counts"].items():
        TOTAL[mode] += n


@events.quitting.add_listener
def write_summary(environment, **kwargs):
    if isinstance(environment.runner, WorkerRunner):
        return
    counts = TOTAL if isinstance(environment.runner, MasterRunner) else COUNTS
    total = environment.stats.total
    decided = counts["model"] + counts["fallback"]
    summary = {
        "scenario": SCENARIO,
        "target_tps": TARGET_TPS,
        "users": USERS,
        "api_replicas": int(os.environ.get("API_REPLICAS", 0)),
        "warmup_seconds": LOAD_WARMUP_S,
        "steady_seconds_planned": LOAD_STEADY_S,
        "requests": total.num_requests,
        "failures": total.num_failures,
        "achieved_tps": round(total.total_rps, 2),
        "p50_ms": total.get_response_time_percentile(0.50),
        "p95_ms": total.get_response_time_percentile(0.95),
        "p99_ms": total.get_response_time_percentile(0.99),
        "error_pct": round(total.fail_ratio * 100, 3),
        "fallback_pct": round(100 * counts["fallback"] / decided, 3) if decided else None,
    }
    (RESULTS_DIR / f"locust_{SCENARIO}_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
