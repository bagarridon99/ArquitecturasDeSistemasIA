"""Train the champion model: python -m trainer.train"""
import json
import time
from datetime import datetime, timezone

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import shap  # noqa: E402
from sklearn.ensemble import IsolationForest  # noqa: E402
from sklearn.metrics import precision_recall_curve  # noqa: E402

from common.config import (  # noqa: E402
    ALIAS_CHAMPION, CHAMPION_DIR, DATA_DIR, FEATURES, RESULTS_DIR, SEED,
)
from common.logging_setup import setup_logging  # noqa: E402
from trainer import core  # noqa: E402
from trainer.reference import build_reference  # noqa: E402

log = setup_logging("trainer")


def plot_pr(y, s, auc_pr, path):
    p, r, _ = precision_recall_curve(y, s)
    plt.figure(figsize=(5.5, 4.5))
    plt.plot(r, p, lw=2)
    plt.xlabel("Recall"); plt.ylabel("Precision")
    plt.title(f"Precision-Recall (test), AUC-PR = {auc_pr:.4f}")
    plt.grid(alpha=0.3); plt.tight_layout(); plt.savefig(path, dpi=140); plt.close()


def plot_confusion(metrics, path):
    fig, axes = plt.subplots(1, 2, figsize=(9, 4))
    for ax, key in zip(axes, ["at_0.7", "at_0.3"]):
        m = metrics[key]["confusion_matrix"]
        mat = np.array([[m["tn"], m["fp"]], [m["fn"], m["tp"]]])
        ax.imshow(mat, cmap="Blues")
        for (i, j), v in np.ndenumerate(mat):
            ax.text(j, i, f"{v:,}", ha="center", va="center",
                    color="white" if v > mat.max() / 2 else "black")
        ax.set_xticks([0, 1], ["pred. legit", "pred. fraude"])
        ax.set_yticks([0, 1], ["real legit", "real fraude"])
        ax.set_title(f"Umbral {metrics[key]['rule']}")
    plt.tight_layout(); plt.savefig(path, dpi=140); plt.close()


def plot_shap(booster, Xte, yte, path):
    rng = np.random.default_rng(SEED)
    fraud_idx = np.where(yte == 1)[0]
    other_idx = rng.choice(np.where(yte == 0)[0], size=1500, replace=False)
    sample = Xte[np.concatenate([fraud_idx, other_idx])]
    values = shap.TreeExplainer(booster).shap_values(sample)
    plt.figure()
    shap.summary_plot(values, sample, feature_names=FEATURES, show=False, max_display=15)
    plt.tight_layout(); plt.savefig(path, dpi=140); plt.close()


def main():
    t0 = time.time()
    csv = DATA_DIR / "creditcard.csv"
    if not csv.exists():
        raise SystemExit(f"Missing {csv}: download the Kaggle mlg-ulb dataset first.")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    CHAMPION_DIR.mkdir(parents=True, exist_ok=True)

    df = core.load_dataset(csv)
    train, val, test = core.split_dataset(df)
    sizes = {n: {"rows": len(d), "frauds": int(d.Class.sum())}
             for n, d in [("train", train), ("val", val), ("test", test)]}
    log.info("split %s", sizes)

    booster, params = core.fit(train, val)
    Xte, yte = core.xy(test)
    scores = core.predict(booster, Xte)
    metrics = core.evaluate(yte, scores)
    metrics["split"] = sizes
    log.info("AUC-PR=%.4f AUC-ROC=%.4f recall@1%%FPR=%.4f", metrics["auc_pr"],
             metrics["auc_roc"], metrics["recall_at_1pct_fpr"])

    # Model files + reference distribution + anomaly detector (trained on train).
    booster.save_model(CHAMPION_DIR / "model.json")
    Xtr, _ = core.xy(train)
    reference = build_reference(Xtr, FEATURES)
    (CHAMPION_DIR / "reference.json").write_text(json.dumps(reference))
    iforest = IsolationForest(n_estimators=100, random_state=SEED, n_jobs=core.N_JOBS).fit(Xtr)
    threshold = float(np.quantile(iforest.score_samples(Xtr), 0.001))
    joblib.dump({"model": iforest, "threshold": threshold, "features": FEATURES},
                CHAMPION_DIR / "iforest.joblib")
    rng = np.random.default_rng(SEED)
    check = Xte[rng.choice(len(Xte), size=min(2000, len(Xte)), replace=False)]
    metrics["onnx"] = core.export_onnx(booster, check, CHAMPION_DIR / "model.onnx")
    log.info("onnx: %s", metrics["onnx"])

    # Artifacts for results/ (evidence) and the simulator.
    plot_pr(yte, scores, metrics["auc_pr"], RESULTS_DIR / "pr_curve.png")
    plot_confusion(metrics, RESULTS_DIR / "confusion_matrix.png")
    plot_shap(booster, Xte, yte, RESULTS_DIR / "shap_summary.png")
    test.reset_index(drop=True).to_parquet(RESULTS_DIR / "test_split.parquet")

    metrics_path = RESULTS_DIR / "metrics.json"
    metrics_path.write_text(json.dumps(metrics, indent=2))
    version = core.register(
        booster, ALIAS_CHAMPION, params, metrics,
        [metrics_path, CHAMPION_DIR / "reference.json", RESULTS_DIR / "pr_curve.png",
         RESULTS_DIR / "confusion_matrix.png", RESULTS_DIR / "shap_summary.png"],
        run_name="champion-initial")
    metrics["model_version"] = f"v{version}"
    metrics_path.write_text(json.dumps(metrics, indent=2))
    (CHAMPION_DIR / "metadata.json").write_text(json.dumps({
        "model_version": f"v{version}", "registered_version": version,
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "features": FEATURES, "best_iteration": params["best_iteration"],
    }, indent=2))
    log.info("registered fraude-xgb v%s as '%s' in %.0fs", version, ALIAS_CHAMPION, time.time() - t0)


if __name__ == "__main__":
    main()
