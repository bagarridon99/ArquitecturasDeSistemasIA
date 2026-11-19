"""Unit tests: guardrails, Luhn, circuit breaker, thresholds, rules and PSI (no stack needed)."""
import math

import numpy as np
import pytest
from pydantic import ValidationError

from common import config
from scoring_api.breaker import ALLOWED, CLOSED, DENIED, HALF_OPEN, OPEN, PROBE, CircuitBreaker
from scoring_api.decision import (
    decision_by_rules, decision_from_score, features_valid, model_response_coherent,
)
from scoring_api.schemas import ScoreRequest, contains_pan, luhn_valid
from common.feature_store import aggregate
from trainer.reference import build_reference, psi_all

VALID_PAN = "4111111111111111"   # Visa test number


def request_body(**overrides):
    body = {
        "transaction_id": "tx-abcdef123456", "card_token": "tok_abcd1234", "customer_ref": "cust_0001",
        "amount_clp": 22000, "channel": "POS", "merchant_mcc": "5411", "event_ts_ms": 1700000000000,
        "features": {name: 0.1 for name in config.FEATURES},
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------- Luhn and PAN
def test_luhn_accepts_valid_and_rejects_invalid():
    assert luhn_valid(VALID_PAN)
    assert not luhn_valid("4111111111111112")


@pytest.mark.parametrize("text", [VALID_PAN, "4111 1111 1111 1111", "4111-1111-1111-1111",
                                  "pago con 4111111111111111 hoy", "3782 822463 10005"])
def test_pan_detected_in_common_formats(text):
    assert contains_pan(text)


@pytest.mark.parametrize("text", ["tx-abcdef123456", "1700000000000", "4111111111111112",
                                  "order-12345", "2026-11-19"])
def test_no_pan_in_ordinary_values(text):
    assert not contains_pan(text)


def test_schema_rejects_pan_in_any_field():
    with pytest.raises(ValidationError) as exc:
        ScoreRequest(**request_body(transaction_id=VALID_PAN))
    assert exc.value.errors()[0]["type"] == "pan_detected"


def test_schema_accepts_nan_features_for_the_fallback():
    features = {name: 0.1 for name in config.FEATURES}
    features["V1"] = float("nan")
    assert math.isnan(ScoreRequest(**request_body(features=features)).features["V1"])


def test_schema_rejects_unknown_and_missing_features():
    with pytest.raises(ValidationError):
        ScoreRequest(**request_body(features={"V1": 1.0}))
    with pytest.raises(ValidationError):
        ScoreRequest(**request_body(unexpected="x"))


# ---------------------------------------------------------------- thresholds and rules
@pytest.mark.parametrize("score,expected", [(0.0, "approve"), (0.2999, "approve"), (0.3, "review"),
                                            (0.7, "review"), (0.7001, "block"), (1.0, "block")])
def test_decision_thresholds(score, expected):
    assert decision_from_score(score) == expected


def test_fallback_rules():
    assert decision_by_rules(50, 100, 1) == "approve"
    assert decision_by_rules(config.RULES_BLOCK_AMOUNT, 0, 0) == "block"
    assert decision_by_rules(10, config.RULES_BLOCK_SUM_5M, 3) == "block"
    assert decision_by_rules(config.RULES_REVIEW_AMOUNT, 0, 0) == "review"
    assert decision_by_rules(10, 10, config.RULES_REVIEW_CNT_5M) == "review"


def test_invalid_features_and_incoherent_model_responses():
    ok = {name: 0.1 for name in config.FEATURES}
    assert features_valid(ok)
    assert not features_valid({**ok, "V3": float("nan")})
    assert not features_valid({**ok, "V3": 1e6})
    assert not features_valid({**ok, "Amount": -1})
    assert model_response_coherent(0.5, "v1")
    assert not model_response_coherent(float("nan"), "v1")
    assert not model_response_coherent(1.5, "v1")
    assert not model_response_coherent(0.5, "other-model")


# ---------------------------------------------------------------- circuit breaker
class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def trip(breaker):
    for _ in range(config.BREAKER_CONSECUTIVE_FAILURES):
        breaker.record(False, breaker.allow())


def test_breaker_opens_after_consecutive_failures():
    breaker = CircuitBreaker(Clock())
    assert breaker.allow() == ALLOWED
    trip(breaker)
    assert breaker.state == OPEN and breaker.allow() == DENIED


def test_breaker_opens_on_high_error_rate():
    breaker = CircuitBreaker(Clock())
    for ok in [True, False] * (config.BREAKER_MIN_CALLS // 2):
        breaker.record(ok, ALLOWED)
    assert breaker.state == OPEN


def test_breaker_half_open_probes_and_closes():
    clock = Clock()
    breaker = CircuitBreaker(clock)
    trip(breaker)
    clock.now += config.BREAKER_OPEN_SECONDS
    assert breaker.allow() == PROBE and breaker.state == HALF_OPEN
    assert breaker.allow() == DENIED          # one probe at a time
    breaker.record(True, PROBE)
    for _ in range(config.BREAKER_HALF_OPEN_SUCCESSES - 1):
        breaker.record(True, breaker.allow())
    assert breaker.state == CLOSED


def test_breaker_reopens_when_a_probe_fails():
    clock = Clock()
    breaker = CircuitBreaker(clock)
    trip(breaker)
    clock.now += config.BREAKER_OPEN_SECONDS
    breaker.record(False, breaker.allow())
    assert breaker.state == OPEN


# ---------------------------------------------------------------- feature store and PSI
def test_window_aggregates():
    assert aggregate([b"t1|10.5", b"t2|20.0", b"broken"]) == (30.5, 2)


def test_psi_is_small_for_the_same_distribution_and_large_after_a_shift():
    rng = np.random.default_rng(0)
    train = rng.normal(size=(20000, 2))
    reference = build_reference(train, ["a", "b"])
    same = psi_all(rng.normal(size=(5000, 2)), ["a", "b"], reference)
    shifted = psi_all(rng.normal(loc=1.5, size=(5000, 2)), ["a", "b"], reference)
    assert max(same.values()) < 0.05
    assert min(shifted.values()) > config.PSI_THRESHOLD
