"""Event schema published to RabbitMQ and consumed by the workers."""
import json
import math
import uuid

from common.config import ROUTING_KEYS


def _clean(value):
    """JSON/Postgres cannot store NaN or Infinity: send null instead."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def build_event(*, transaction_id, customer_ref, card_token, decision, mode, score,
                model_version, features, amount_clp, event_ts_ms) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "transaction_id": transaction_id,
        "customer_ref": customer_ref,
        "card_token": card_token,
        "decision": decision,
        "mode": mode,
        "score": _clean(score),            # internal use only, never returned to clients
        "model_version": model_version,
        "features": {k: _clean(v) for k, v in features.items()},
        "amount_clp": amount_clp,
        "event_ts_ms": event_ts_ms,
    }


def routing_key(decision: str) -> str:
    return ROUTING_KEYS[decision]


def encode(event: dict) -> bytes:
    return json.dumps(event, allow_nan=False).encode()
