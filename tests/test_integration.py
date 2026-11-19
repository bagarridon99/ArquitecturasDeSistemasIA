"""The 15 test cases of the technical report (TC-01 ... TC-15), against the running stack."""
import asyncio
import json
import os
import socket
import threading
import time
from argparse import Namespace
from collections import Counter

import aiohttp
import psycopg
import pytest
import requests

from conftest import (
    ADMIN_DATABASE_URL, CORE_KEY, DATABASE_URL, GATEWAY, PROMETHEUS, RABBITMQ_API, RABBITMQ_AUTH,
    SUPERVISOR_KEY, audit_has, compose_container, fixture, post_score, prom_query, wait_for,
    wait_model_mode,
)

pytestmark = pytest.mark.integration
MLFLOW_URL = os.environ.get("MLFLOW_URL", "http://mlflow:5000")


def case_row(transaction_id: str):
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        return conn.execute("SELECT id, shap IS NOT NULL FROM cases WHERE transaction_id = %s",
                            (transaction_id,)).fetchone()


def alert_state(name: str) -> str | None:
    alerts = requests.get(f"{PROMETHEUS}/api/v1/alerts", timeout=10).json()["data"]["alerts"]
    states = [a["state"] for a in alerts if a["labels"]["alertname"] == name]
    return "firing" if "firing" in states else (states[0] if states else None)


def champion_version() -> int:
    r = requests.get(f"{MLFLOW_URL}/api/2.0/mlflow/registered-models/alias",
                     params={"name": "fraude-xgb", "alias": "champion"}, timeout=10)
    return int(r.json()["model_version"]["version"])


def run_simulator(tps: float, duration: float, drift: float):
    from simulator import simulate
    args = Namespace(tps=tps, duration=duration, fraud_boost=20.0, drift=drift, labels=True,
                     url=GATEWAY, api_key=CORE_KEY, concurrency=100, seed=None)
    return asyncio.run(simulate.run(args))


# ------------------------------------------------------------------ TC-01 .. TC-03
def test_tc01_legitimate_transaction_is_approved():
    r = post_score(fixture("legit"))
    assert r.status_code == 200
    assert (r.json()["decision"], r.json()["mode"]) == ("approve", "model")


def test_tc02_obvious_fraud_is_blocked():
    r = post_score(fixture("fraud"))
    assert r.status_code == 200
    assert (r.json()["decision"], r.json()["mode"]) == ("block", "model")


def test_tc03_gray_zone_is_reviewed_and_creates_a_case():
    body = fixture("gray")
    r = post_score(body)
    assert (r.status_code, r.json()["decision"]) == (200, "review")
    assert wait_for(lambda: case_row(body["transaction_id"]), 20), "case was not created"
    assert wait_for(lambda: (case_row(body["transaction_id"]) or (0, False))[1], 20), "case has no SHAP"


# ------------------------------------------------------------------ TC-04 .. TC-06
@pytest.mark.parametrize("key", [None, "wrong-key"])
def test_tc04_invalid_api_key_is_401_and_publishes_nothing(key):
    body = fixture("legit")
    assert post_score(body, key=key).status_code == 401
    time.sleep(3)
    assert not audit_has(body["transaction_id"])


def test_tc05_pan_in_the_payload_is_422_and_not_recorded():
    pan = "4111111111111111"
    r = post_score(fixture("legit", transaction_id=pan))
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "pan_detected"
    assert pan not in r.text                      # the card number is never echoed back
    time.sleep(3)
    assert not audit_has(pan)


def _nan_feature():
    body = fixture("legit")
    body["features"]["V1"] = float("nan")
    return {"raw": json.dumps(body)}


def _out_of_range_feature():
    body = fixture("legit")
    body["features"]["V3"] = 1e6
    return {"raw": json.dumps(body)}


@pytest.mark.parametrize("make_request", [_nan_feature, _out_of_range_feature])
def test_tc06_invalid_features_are_decided_by_rules(make_request):
    r = post_score(None, raw=make_request()["raw"])
    assert r.status_code == 200
    assert r.json()["mode"] == "fallback"


def test_tc06_model_returning_nan_falls_back(redis_client, clean_flags):
    redis_client.set("flags:inject_nan", 1)
    time.sleep(2.5)                               # the model service reads flags every second
    r = post_score(fixture("legit"))
    assert (r.status_code, r.json()["mode"]) == (200, "fallback")


# ------------------------------------------------------------------ TC-07, TC-08
def _breaker_states() -> list[float]:
    states = []
    for ip in socket.gethostbyname_ex("scoring-api")[2]:
        text = requests.get(f"http://{ip}:8000/metrics", timeout=5).text
        line = next(l for l in text.splitlines() if l.startswith("breaker_state "))
        states.append(float(line.split()[1]))
    return states


@pytest.mark.slow
def test_tc07_model_service_down_falls_back_opens_breaker_and_alerts():
    model = compose_container("model-service")
    modes, breaker_open, alert = [], False, None
    model.stop()
    try:
        deadline = time.time() + 240
        while time.time() < deadline and not (breaker_open and alert):
            r = post_score(fixture("legit"))
            assert r.status_code == 200
            modes.append(r.json()["mode"])
            if len(modes) % 40 == 0:
                breaker_open = breaker_open or max(_breaker_states()) == 1.0
                alert = alert or (alert_state("FallbackAlto") in ("pending", "firing"))
            time.sleep(0.05)
    finally:
        model.start()
        assert wait_model_mode(timeout=180), "model did not recover after restart"
    assert set(modes[-20:]) == {"fallback"}
    assert breaker_open, "circuit breaker never opened"
    assert alert, "FallbackAlto alert did not fire"


def test_tc08_slow_model_times_out_within_the_global_deadline(redis_client, clean_flags):
    redis_client.set("flags:inject_latency_ms", 120)   # above the 60 ms timeout
    time.sleep(2.5)
    elapsed = []
    for _ in range(4):
        started = time.perf_counter()
        r = post_score(fixture("legit"))
        elapsed.append(time.perf_counter() - started)
        assert (r.status_code, r.json()["mode"]) == (200, "fallback")
    assert max(elapsed) <= 0.180, f"slowest fallback took {max(elapsed) * 1000:.0f} ms"


# ------------------------------------------------------------------ TC-09, TC-10, TC-11, TC-12
def test_tc09_rate_limit_returns_429():
    body = json.dumps(fixture("legit"))
    headers = {"X-API-Key": CORE_KEY, "Content-Type": "application/json"}

    async def burst() -> Counter:
        counts = Counter()
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=400)) as session:
            async def one():
                async with session.post(f"{GATEWAY}/v1/score", data=body, headers=headers) as resp:
                    await resp.read()
                    counts[resp.status] += 1
            await asyncio.gather(*[one() for _ in range(15000)])
        return counts

    counts = asyncio.run(burst())
    time.sleep(3)                                   # let the limiter drain
    assert counts[429] > 0, f"no 429 in the burst: {dict(counts)}"
    assert counts[200] > 0


def test_tc10_poison_message_goes_to_the_dlq_after_three_attempts():
    def dlq_size() -> int:
        return requests.get(f"{RABBITMQ_API}/api/queues/%2F/q.dlq", auth=RABBITMQ_AUTH).json()["messages"]

    before, started = dlq_size(), int(time.time())
    published = requests.post(
        f"{RABBITMQ_API}/api/exchanges/%2F/amq.default/publish", auth=RABBITMQ_AUTH,
        json={"properties": {"delivery_mode": 2}, "routing_key": "q.cases",
              "payload": "{this is not json", "payload_encoding": "string"}).json()
    assert published["routed"]
    assert wait_for(lambda: dlq_size() > before, 30), "poison message never reached q.dlq"
    logs = compose_container("case-service").logs(since=started).decode()
    attempts = [l for l in logs.splitlines() if "queue=q.cases attempt=" in l]
    assert len(attempts) == 3, attempts
    body = fixture("gray")                           # the consumer is still healthy
    assert post_score(body).json()["decision"] == "review"
    assert wait_for(lambda: case_row(body["transaction_id"]), 20)


def test_tc11_response_never_contains_the_score():
    for name in ("legit", "fraud", "gray"):
        r = post_score(fixture(name))
        assert set(r.json()) == {"transaction_id", "decision", "mode"}
        assert "score" not in r.text


def test_tc12_audit_log_is_immutable():
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        for sql in ("UPDATE audit_log SET decision = 'approve'", "DELETE FROM audit_log",
                    "TRUNCATE audit_log"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql)
    with psycopg.connect(ADMIN_DATABASE_URL, autocommit=True) as conn:   # even a superuser
        with pytest.raises(psycopg.Error, match="append-only"):
            conn.execute("UPDATE audit_log SET decision = 'approve' "
                         "WHERE id = (SELECT min(id) FROM audit_log)")
        with pytest.raises(psycopg.Error, match="append-only"):
            conn.execute("TRUNCATE audit_log")


# ------------------------------------------------------------------ TC-13
def test_tc13_panic_button_forces_rules(clean_flags):
    panic = f"{GATEWAY}/v1/admin/panic"
    assert requests.post(panic, json={"enabled": True},
                         headers={"X-API-Key": CORE_KEY}).status_code == 403
    assert requests.post(panic, json={"enabled": True},
                         headers={"X-API-Key": SUPERVISOR_KEY}).json() == {"enabled": True}
    for name in ("legit", "fraud", "gray"):
        assert post_score(fixture(name)).json()["mode"] == "fallback"
    requests.post(panic, json={"enabled": False}, headers={"X-API-Key": SUPERVISOR_KEY})
    assert post_score(fixture("legit")).json()["mode"] == "model"


# ------------------------------------------------------------------ TC-14, TC-15
@pytest.mark.slow
def test_tc14_injected_drift_raises_psi_and_fires_the_alert(redis_client):
    redis_client.set("flags:retrain_paused", 1, ex=900)    # this test only checks detection
    summary = run_simulator(tps=60, duration=45, drift=2.0)
    assert summary["sent"] > 2000
    def psi():
        result = prom_query("max(drift_psi_max)")
        return float(result[0]["value"][1]) if result else 0.0
    assert wait_for(lambda: psi() > 0.2, 90), f"PSI never exceeded 0.2 (last {psi()})"
    assert wait_for(lambda: alert_state("DriftPSIAlto") == "firing", 150), "DriftPSIAlto did not fire"


@pytest.mark.slow
def test_tc15_degraded_canary_is_rolled_back_automatically(redis_client):
    champion_before = champion_version()
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        started = conn.execute("SELECT now()").fetchone()[0]
    redis_client.delete("flags:retrain_paused")
    redis_client.set("flags:force_bad_candidate", 1, ex=1800)   # candidate degrades under real traffic
    stop = threading.Event()

    def traffic():                       # drifted, labeled traffic during the whole cycle
        while not stop.is_set():
            run_simulator(tps=40, duration=30, drift=2.0)

    worker = threading.Thread(target=traffic, daemon=True)
    worker.start()

    def events():
        with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
            return conn.execute("SELECT event, detail FROM model_events WHERE created_at > %s ORDER BY id",
                                (started,)).fetchall()

    try:
        done = wait_for(lambda: any(e == "rollback" for e, _ in events()), 600, interval=5)
    finally:
        # Pause first: with no cooldown the monitor would otherwise start another cycle while
        # the traffic thread winds down.
        redis_client.set("flags:retrain_paused", 1, ex=900)
        redis_client.delete("flags:force_bad_candidate")
        stop.set()
        worker.join(timeout=60)
    names = [e for e, _ in events()]
    assert done, f"no rollback within 10 minutes; events: {names}"
    for expected in ("retrain_started", "canary_started", "rollback"):
        assert expected in names, names
    assert names.index("canary_started") < names.index("rollback")
    assert champion_version() == champion_before, "the champion changed: rollback did not hold"

    def settled():                       # a cycle started just before the pause must also end
        state = json.loads(redis_client.get("drift:state") or b'{"state": "idle"}')["state"]
        return state == "idle" and redis_client.get("flags:canary_pct") in (b"0", None)

    assert wait_for(settled, 600, interval=5), "the monitor did not return to idle with canary at 0"
    assert champion_version() == champion_before
    wait_model_mode()
