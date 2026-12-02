"""SageMaker training script (script mode, built-in XGBoost 1.7 container).

Same recipe as services/trainer/train.py: stratified 70/15/15 split with a fixed seed, features
V1..V28 + Amount (Time is dropped), XGBoost with scale_pos_weight and early stopping. Writes the model as
`xgboost-model` (pickle, the format the container's serving stack loads) and metrics.json.
"""
import json
import os
import pickle
import time

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import average_precision_score, confusion_matrix, precision_recall_fscore_support, roc_auc_score
from sklearn.model_selection import train_test_split

SEED = 42
FEATURES = [f"V{i}" for i in range(1, 29)] + ["Amount"]


def metrics_at(y, proba, threshold):
    pred = (proba >= threshold).astype(int)
    p, r, f1, _ = precision_recall_fscore_support(y, pred, average="binary", zero_division=0)
    tn, fp, fn, tp = confusion_matrix(y, pred).ravel()
    return {"threshold": threshold, "precision": float(p), "recall": float(r), "f1": float(f1),
            "tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn)}


def main():
    train_dir = os.environ.get("SM_CHANNEL_TRAIN", "/opt/ml/input/data/train")
    model_dir = os.environ.get("SM_MODEL_DIR", "/opt/ml/model")
    out_dir = os.environ.get("SM_OUTPUT_DATA_DIR", "/opt/ml/output/data")
    df = pd.read_csv(os.path.join(train_dir, "creditcard.csv"))
    X, y = df[FEATURES], df["Class"]
    X_tr, X_tmp, y_tr, y_tmp = train_test_split(X, y, test_size=0.30, stratify=y, random_state=SEED)
    X_va, X_te, y_va, y_te = train_test_split(X_tmp, y_tmp, test_size=0.50, stratify=y_tmp, random_state=SEED)

    spw = float((y_tr == 0).sum() / (y_tr == 1).sum())
    dtr, dva, dte = (xgb.DMatrix(a, label=b, feature_names=FEATURES) for a, b in ((X_tr, y_tr), (X_va, y_va), (X_te, y_te)))
    params = {"objective": "binary:logistic", "eval_metric": "aucpr", "max_depth": 6, "eta": 0.1,
              "subsample": 0.8, "colsample_bytree": 0.8, "scale_pos_weight": spw, "seed": SEED, "tree_method": "hist"}
    t0 = time.time()
    booster = xgb.train(params, dtr, num_boost_round=500, evals=[(dva, "validation")],
                        early_stopping_rounds=30, verbose_eval=25)
    train_seconds = time.time() - t0

    proba = booster.predict(dte, iteration_range=(0, booster.best_iteration + 1))
    metrics = {
        "auc_pr": float(average_precision_score(y_te, proba)),
        "auc_roc": float(roc_auc_score(y_te, proba)),
        "best_iteration": int(booster.best_iteration),
        "train_seconds": round(train_seconds, 1),
        "rows": {"train": len(X_tr), "validation": len(X_va), "test": len(X_te)},
        "xgboost_version": xgb.__version__,
        "at_0.7": metrics_at(y_te, proba, 0.7),
        "at_0.3": metrics_at(y_te, proba, 0.3),
    }
    print("METRICS " + json.dumps(metrics))

    os.makedirs(model_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(model_dir, "xgboost-model"), "wb") as fh:
        pickle.dump(booster, fh)
    with open(os.path.join(out_dir, "metrics.json"), "w") as fh:
        json.dump(metrics, fh, indent=2)


if __name__ == "__main__":
    main()
