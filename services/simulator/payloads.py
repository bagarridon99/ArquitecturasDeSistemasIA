"""Build score requests from the held-out test split (shared by the simulator and Locust)."""
import random
import string
import time

import numpy as np
import pandas as pd

from common.config import DRIFT_FEATURES, FEATURES, RESULTS_DIR, SEED, SIM_CUSTOMERS


def load_split() -> pd.DataFrame:
    df = pd.read_parquet(RESULTS_DIR / "test_split.parquet").reset_index(drop=True)
    # The dataset has no customer id: assign synthetic ones, deterministically per row.
    df["customer"] = np.random.default_rng(SEED).integers(0, SIM_CUSTOMERS, size=len(df))
    return df


def apply_drift(df: pd.DataFrame, k: float) -> pd.DataFrame:
    """Shift the mean of ~6 variables by k standard deviations (std of the split)."""
    if k:
        df = df.copy()
        for name in DRIFT_FEATURES:
            df[name] = df[name] + k * df[name].std()
    return df


def new_run_id() -> str:
    # Letters only: long digit runs in ids could look like card numbers (Luhn guardrail).
    return "".join(random.choices(string.ascii_lowercase, k=6))


def build_payload(row: dict, transaction_id: str) -> dict:
    customer = int(row["customer"])
    return {
        "transaction_id": transaction_id,
        "card_token": f"tok_cust{customer:04d}",
        "customer_ref": f"cust_{customer:04d}",
        "amount_clp": int(round(row["Amount"] * 1000)),   # simulation: dataset euros -> CLP
        "channel": "ECOMMERCE",
        "merchant_mcc": "5411",
        "event_ts_ms": int(time.time() * 1000),
        "features": {name: float(row[name]) for name in FEATURES},
    }
