"""Input guardrails: strict types and ranges, plus PAN detection (Luhn)."""
import re
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from common.config import FEATURES

# 13-19 digits: plain, grouped 4-4-4-4(-n), or Amex 4-6-5. Digit runs inside longer
# numbers are not candidates, which avoids false positives on long numeric ids.
PAN_CANDIDATE = re.compile(
    r"(?<!\d)(?:\d{4}(?:[ -]\d{4}){2,3}(?:[ -]\d{1,3})?|\d{4}[ -]\d{6}[ -]\d{5}|\d{13,19})(?!\d)")


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def contains_pan(text: str) -> bool:
    for match in PAN_CANDIDATE.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            return True
    return False


def _scan(value) -> bool:
    if isinstance(value, str):
        return contains_pan(value)
    if isinstance(value, dict):
        return any(_scan(k) or _scan(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_scan(v) for v in value)
    return False


class Channel(str, Enum):
    POS = "POS"
    ECOMMERCE = "ECOMMERCE"
    ATM = "ATM"
    APP = "APP"


class ScoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]
    card_token: Annotated[str, StringConstraints(pattern=r"^tok_[A-Za-z0-9_-]{4,60}$")]
    customer_ref: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{3,40}$")]
    amount_clp: Annotated[int, Field(strict=True, ge=0, le=10**10)]
    channel: Channel
    merchant_mcc: Annotated[str, StringConstraints(pattern=r"^\d{4}$")]
    event_ts_ms: Annotated[int, Field(strict=True, ge=0)]
    # NaN or out-of-range values are accepted here and routed to the rules
    # fallback (mode=fallback) instead of being rejected.
    features: dict[str, float]

    @model_validator(mode="before")
    @classmethod
    def reject_pan(cls, data):
        if _scan(data):
            raise PydanticCustomError("pan_detected", "payload contains a card number")
        return data

    @field_validator("features")
    @classmethod
    def exact_feature_names(cls, value):
        if set(value) != set(FEATURES):
            raise PydanticCustomError("invalid_features", "features must be exactly V1..V28 and Amount")
        return value


class ScoreResponse(BaseModel):
    """The only fields a client ever receives: never the score."""
    transaction_id: str
    decision: Literal["approve", "review", "block"]
    mode: Literal["model", "fallback"]


class PanicRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class PromoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
