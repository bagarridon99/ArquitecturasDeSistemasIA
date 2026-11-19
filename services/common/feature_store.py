"""Online feature store in Redis: per-customer 5-minute window of (ts, amount)."""
from common.config import WINDOW_5M_MS

KEY_TTL_S = 600


def effective_ts(ts_ms: int, now_ms: int) -> int:
    """Event time, unless it is outside the window (then server time)."""
    return ts_ms if abs(ts_ms - now_ms) < WINDOW_5M_MS else now_ms


def key(customer_ref: str) -> str:
    return f"feat:{customer_ref}"


def member(transaction_id: str, amount: float) -> str:
    return f"{transaction_id}|{amount}"


def queue_window_read(pipe, customer_ref: str, now_ms: int) -> None:
    """Queue trim + read of the window on a Redis pipeline (two commands)."""
    start = now_ms - WINDOW_5M_MS
    pipe.zremrangebyscore(key(customer_ref), "-inf", start)
    pipe.zrangebyscore(key(customer_ref), start, "+inf")


def queue_add(pipe, customer_ref: str, transaction_id: str, amount: float, ts_ms: int) -> None:
    """Idempotent: the same (transaction, amount) member is stored once."""
    pipe.zadd(key(customer_ref), {member(transaction_id, amount): ts_ms})
    pipe.expire(key(customer_ref), KEY_TTL_S)


def aggregate(members) -> tuple[float, int]:
    total, count = 0.0, 0
    for m in members:
        raw = m.decode() if isinstance(m, bytes) else m
        try:
            total += float(raw.rsplit("|", 1)[1])
            count += 1
        except (IndexError, ValueError):
            continue
    return total, count
