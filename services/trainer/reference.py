"""Reference distribution (deciles) and PSI, shared by trainer and drift monitor."""
import numpy as np

EPS = 1e-4


def build_reference(X: np.ndarray, features: list[str]) -> dict:
    """Per feature: decile cut points of the training data and expected bin shares."""
    ref = {}
    for j, name in enumerate(features):
        col = X[:, j]
        cuts = np.unique(np.quantile(col, np.linspace(0.1, 0.9, 9)))
        idx = np.searchsorted(cuts, col, side="right")
        expected = np.bincount(idx, minlength=len(cuts) + 1) / len(col)
        ref[name] = {"cuts": cuts.tolist(), "expected": expected.tolist()}
    return ref


def psi(values: np.ndarray, cuts: list[float], expected: list[float]) -> float:
    idx = np.searchsorted(np.asarray(cuts), values, side="right")
    actual = np.bincount(idx, minlength=len(cuts) + 1) / max(len(values), 1)
    e = np.clip(np.asarray(expected), EPS, None)
    a = np.clip(actual, EPS, None)
    return float(np.sum((a - e) * np.log(a / e)))


def psi_all(X: np.ndarray, features: list[str], reference: dict) -> dict[str, float]:
    return {
        name: psi(X[:, j], reference[name]["cuts"], reference[name]["expected"])
        for j, name in enumerate(features)
    }
