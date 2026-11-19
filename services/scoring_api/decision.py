"""Decision by score thresholds and the deterministic rules fallback."""
import math
import re

from common import config


def decision_from_score(score: float) -> str:
    """score < 0.3 approve; 0.3-0.7 review; > 0.7 block."""
    if score < config.APPROVE_BELOW:
        return "approve"
    if score > config.BLOCK_ABOVE:
        return "block"
    return "review"


def decision_by_rules(amount: float, sum_5m: float, cnt_5m: int) -> str:
    """Fallback without a model: Amount plus the 5-minute aggregates per customer."""
    if sum_5m >= config.RULES_BLOCK_SUM_5M or amount >= config.RULES_BLOCK_AMOUNT:
        return "block"
    if cnt_5m >= config.RULES_REVIEW_CNT_5M or amount >= config.RULES_REVIEW_AMOUNT:
        return "review"
    return "approve"


def features_valid(features: dict[str, float]) -> bool:
    for name, value in features.items():
        if not math.isfinite(value):
            return False
        if name == "Amount":
            if not 0 <= value <= config.AMOUNT_MAX:
                return False
        elif abs(value) > config.FEATURE_ABS_MAX:
            return False
    return True


def model_response_coherent(score: float, model_version: str) -> bool:
    """NaN, out-of-range scores or an unexpected version are treated as a failure."""
    return (not math.isnan(score) and 0.0 <= score <= 1.0
            and re.match(config.MODEL_VERSION_PATTERN, model_version) is not None)
