"""Training, evaluation and registry helpers (reused by the drift monitor)."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import (
    accuracy_score, average_precision_score, confusion_matrix, f1_score,
    precision_score, recall_score, roc_auc_score, roc_curve,
)
from sklearn.model_selection import train_test_split

from common.config import (
    APPROVE_BELOW, BLOCK_ABOVE, EXPERIMENT_NAME, FEATURES,
    MLFLOW_TRACKING_URI, MODEL_NAME, SEED,
)

N_JOBS = min(os.cpu_count() or 2, 8)


def load_dataset(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    return df[FEATURES + ["Class"]].astype({"Class": int})


def split_dataset(df: pd.DataFrame):
    """Stratified 70/15/15 with a fixed seed."""
    train_val, test = train_test_split(
        df, test_size=0.15, stratify=df["Class"], random_state=SEED)
    train, val = train_test_split(
        train_val, test_size=0.15 / 0.85, stratify=train_val["Class"], random_state=SEED)
    return train, val, test


def xy(df: pd.DataFrame):
    return df[FEATURES].to_numpy(dtype=np.float32), df["Class"].to_numpy(dtype=int)


def fit(train: pd.DataFrame, val: pd.DataFrame) -> tuple[xgb.Booster, dict]:
    """XGBoost with scale_pos_weight and early stopping on the validation set.

    Returns the booster truncated at the best iteration, so predictions do not
    depend on how a consumer treats early stopping.
    """
    Xtr, ytr = xy(train)
    Xva, yva = xy(val)
    pos = int(ytr.sum())
    neg = len(ytr) - pos
    params = dict(
        n_estimators=2000, learning_rate=0.05, max_depth=5, subsample=0.8,
        colsample_bytree=0.8, scale_pos_weight=neg / max(pos, 1),
        eval_metric="aucpr", early_stopping_rounds=50, tree_method="hist",
        random_state=SEED, n_jobs=N_JOBS,
    )
    clf = xgb.XGBClassifier(**params)
    clf.fit(Xtr, ytr, eval_set=[(Xva, yva)], verbose=False)
    booster = clf.get_booster()[: clf.best_iteration + 1]
    params["best_iteration"] = int(clf.best_iteration)
    return booster, params


def predict(booster: xgb.Booster, X: np.ndarray) -> np.ndarray:
    return booster.inplace_predict(np.ascontiguousarray(X, dtype=np.float32))


def recall_at_fpr(y: np.ndarray, s: np.ndarray, fpr_max: float = 0.01) -> float:
    fpr, tpr, _ = roc_curve(y, s)
    return float(tpr[fpr <= fpr_max].max())


def threshold_metrics(y: np.ndarray, s: np.ndarray, t: float, inclusive: bool) -> dict:
    pred = (s >= t) if inclusive else (s > t)
    tn, fp, fn, tp = confusion_matrix(y, pred, labels=[0, 1]).ravel()
    return {
        "threshold": t,
        "rule": f"score {'>=' if inclusive else '>'} {t}",
        "accuracy": float(accuracy_score(y, pred)),
        "precision": float(precision_score(y, pred, zero_division=0)),
        "recall": float(recall_score(y, pred, zero_division=0)),
        "f1": float(f1_score(y, pred, zero_division=0)),
        "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
    }


def business_metrics(y: np.ndarray, s: np.ndarray) -> dict:
    """Three-way decision with the business definitions of CLAUDE.md."""
    decision = np.where(s < APPROVE_BELOW, "approve", np.where(s > BLOCK_ABOVE, "block", "review"))
    blocks = int((decision == "block").sum())
    return {
        "approve": int((decision == "approve").sum()),
        "review": int((decision == "review").sum()),
        "block": blocks,
        "fraude_efectivo": float(((decision == "approve") & (y == 1)).sum() / len(y)),
        "falsos_positivos": float(((decision == "block") & (y == 0)).sum() / blocks) if blocks else 0.0,
    }


def evaluate(y: np.ndarray, s: np.ndarray) -> dict:
    return {
        "auc_pr": float(average_precision_score(y, s)),
        "auc_roc": float(roc_auc_score(y, s)),
        "recall_at_1pct_fpr": recall_at_fpr(y, s),
        "at_0.7": threshold_metrics(y, s, BLOCK_ABOVE, inclusive=False),
        "at_0.3": threshold_metrics(y, s, APPROVE_BELOW, inclusive=True),
        "decisions": business_metrics(y, s),
    }


def flatten(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[key] = float(v)
    return out


def export_onnx(booster: xgb.Booster, X_check: np.ndarray, path: Path) -> dict:
    """Optional ONNX export; kept only if parity with the native model is <= 1e-4."""
    try:
        import onnxruntime as ort
        from onnxmltools import convert_xgboost
        from onnxmltools.convert.common.data_types import FloatTensorType

        model = convert_xgboost(
            booster, initial_types=[("input", FloatTensorType([None, len(FEATURES)]))])
        path.write_bytes(model.SerializeToString())
        sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        out = sess.run(None, {"input": X_check.astype(np.float32)})
        probs = out[1]
        p1 = np.array([r[1] for r in probs]) if isinstance(probs, list) else np.asarray(probs)[:, 1]
        diff = float(np.max(np.abs(p1 - predict(booster, X_check))))
        if diff > 1e-4:
            path.unlink(missing_ok=True)
            return {"exported": False, "reason": "parity", "max_abs_diff": diff}
        return {"exported": True, "max_abs_diff": diff}
    except Exception as exc:  # ONNX is optional
        path.unlink(missing_ok=True)
        return {"exported": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}


def register(booster: xgb.Booster, alias: str, params: dict, metrics: dict,
             artifacts: list[Path], run_name: str) -> int:
    """Log a run to MLflow, register the model and point `alias` at the new version."""
    import mlflow
    from mlflow.tracking import MlflowClient

    mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
    mlflow.set_experiment(EXPERIMENT_NAME)
    with mlflow.start_run(run_name=run_name) as run:
        mlflow.log_params({k: v for k, v in params.items()})
        mlflow.log_metrics(flatten(metrics))
        for f in artifacts:
            mlflow.log_artifact(str(f))
        mlflow.xgboost.log_model(
            booster, "model", registered_model_name=MODEL_NAME, model_format="json",
            pip_requirements=[f"xgboost=={xgb.__version__}"])
        run_id = run.info.run_id
    client = MlflowClient(MLFLOW_TRACKING_URI)
    versions = client.search_model_versions(f"name='{MODEL_NAME}'")
    version = max(int(v.version) for v in versions if v.run_id == run_id)
    client.set_registered_model_alias(MODEL_NAME, alias, str(version))
    return version

