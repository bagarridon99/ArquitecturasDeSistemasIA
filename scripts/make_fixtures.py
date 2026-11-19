"""Build request fixtures (legit / fraud / gray zone) from real test-split rows.

Run: docker compose --profile tools run --rm bench python scripts/make_fixtures.py
"""
import json

import numpy as np
import pandas as pd

from common.config import FEATURES, RESULTS_DIR
from common.model_store import load_local_champion

OUT = RESULTS_DIR.parent / "tests" / "fixtures"


def payload(name: str, row, score: float) -> dict:
    return {
        "transaction_id": f"fixture-{name}-0001",
        "card_token": "tok_fixture0001",
        "customer_ref": "cust_fixture",
        "amount_clp": int(round(float(row["Amount"]) * 1000)),
        "channel": "ECOMMERCE",
        "merchant_mcc": "5411",
        "event_ts_ms": 1700000000000,
        "features": {f: float(row[f]) for f in FEATURES},
    }, {"fixture": name, "class": int(row["Class"]), "champion_score": round(score, 4)}


def main():
    df = pd.read_parquet(RESULTS_DIR / "test_split.parquet")
    booster, _ = load_local_champion()
    df["score"] = booster.inplace_predict(df[FEATURES].to_numpy(dtype=np.float32))
    legit = df[(df.Class == 0) & (df.score < 0.01)]
    legit = legit.iloc[(legit.Amount - legit.Amount.median()).abs().argsort()[:1]].iloc[0]
    fraud = df[(df.Class == 1) & (df.score > 0.95)].sort_values("score", ascending=False).iloc[0]
    gray = df.iloc[(df.score - 0.5).abs().argsort()[:1]].iloc[0]
    OUT.mkdir(parents=True, exist_ok=True)
    for name, row in [("legit", legit), ("fraud", fraud), ("gray", gray)]:
        body, info = payload(name, row, float(row.score))
        (OUT / f"{name}.json").write_text(json.dumps(body, indent=2))
        print(info)


if __name__ == "__main__":
    main()
