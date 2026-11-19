"""Shared helpers. Integration tests run against the stack started with `make up`."""
import json
import os
import time
import uuid
from pathlib import Path

import docker
import psycopg
import pytest
import redis
import requests

FIXTURES = Path(__file__).parent / "fixtures"
GATEWAY = os.environ.get("GATEWAY_URL", "http://nginx:80")
CORE_KEY = os.environ.get("API_KEY_CORE", "core-demo-key")
ANALYST_KEY = os.environ.get("API_KEY_ANALYST", "analyst-demo-key")
SUPERVISOR_KEY = os.environ.get("API_KEY_SUPERVISOR", "supervisor-demo-key")
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
ADMIN_DATABASE_URL = os.environ.get("ADMIN_DATABASE_URL", "")
RABBITMQ_API = os.environ.get("RABBITMQ_API", "http://rabbitmq:15672")
RABBITMQ_AUTH = (os.environ.get("RABBITMQ_DEFAULT_USER", "fraude"), os.environ.get("RABBITMQ_DEFAULT_PASS", ""))
PROMETHEUS = os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: needs the whole stack running (make up)")
    config.addinivalue_line("markers", "slow: takes minutes (alerts, retraining cycle)")


def new_id(prefix: str = "tc") -> str:
    # 12 hex characters: a run of 13+ digits (which could look like a card number) cannot occur.
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def fixture(name: str, **overrides) -> dict:
    """Request body from tests/fixtures with a fresh transaction id and customer."""
    body = json.loads((FIXTURES / f"{name}.json").read_text())
    body["transaction_id"] = new_id(name)
    body["customer_ref"] = new_id("cust")
    body["event_ts_ms"] = int(time.time() * 1000)
    body.update(overrides)
    return body


def post_score(body, key=CORE_KEY, raw: str | None = None, timeout=10):
    """POST /v1/score. `raw` sends a hand-built JSON string (needed for NaN)."""
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["X-API-Key"] = key
    data = raw if raw is not None else json.dumps(body)
    return requests.post(f"{GATEWAY}/v1/score", data=data, headers=headers, timeout=timeout)


def audit_has(transaction_id: str) -> bool:
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        return conn.execute("SELECT 1 FROM audit_log WHERE transaction_id = %s",
                            (transaction_id,)).fetchone() is not None


def wait_for(predicate, timeout: float, interval: float = 1.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def prom_query(query: str):
    data = requests.get(f"{PROMETHEUS}/api/v1/query", params={"query": query}, timeout=10).json()
    return data["data"]["result"]


def compose_container(service: str):
    client = docker.from_env()
    found = client.containers.list(all=True, filters={"label": f"com.docker.compose.service={service}"})
    assert found, f"no container for service {service}"
    return found[0]


def wait_model_mode(consecutive: int = 20, timeout: float = 90) -> bool:
    """Send legit transactions until `consecutive` of them are decided by the model
    (every API replica has a closed breaker)."""
    deadline, streak = time.time() + timeout, 0
    while time.time() < deadline:
        r = post_score(fixture("legit"))
        streak = streak + 1 if r.ok and r.json()["mode"] == "model" else 0
        if streak >= consecutive:
            return True
        time.sleep(0.2)
    return False


@pytest.fixture(autouse=True)
def stack_ready(request):
    """Integration tests need the whole stack: wait (once) until /readyz answers 200."""
    if request.node.get_closest_marker("integration") is None or _READY["ok"]:
        return
    deadline = time.time() + 300
    while time.time() < deadline:
        try:
            if requests.get(f"{GATEWAY}/readyz", timeout=3).status_code == 200:
                _READY["ok"] = True
                return
        except requests.RequestException:
            pass
        time.sleep(3)
    pytest.fail("the stack is not ready: run `make up` and `make train` first")


_READY = {"ok": False}


@pytest.fixture(scope="session")
def redis_client():
    client = redis.Redis.from_url(REDIS_URL)
    yield client
    client.close()


@pytest.fixture
def clean_flags(redis_client):
    """Remove every fault-injection flag after a test and wait for the model to answer again."""
    yield
    for flag in ("flags:panic", "flags:inject_latency_ms", "flags:inject_nan"):
        redis_client.delete(flag)
    wait_model_mode()
