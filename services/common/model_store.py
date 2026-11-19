"""Load model versions from the MLflow registry (with a local fallback)."""
import json
import tempfile
from pathlib import Path

import xgboost as xgb

from common.config import CHAMPION_DIR, MLFLOW_TRACKING_URI, MODEL_NAME

CACHE_DIR = Path(tempfile.gettempdir()) / "model-cache"


def _client():
    import mlflow
    from mlflow.tracking import MlflowClient

    mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
    return MlflowClient(MLFLOW_TRACKING_URI)


def booster_from(path: Path) -> xgb.Booster:
    booster = xgb.Booster()
    booster.load_model(str(path))
    booster.set_param({"nthread": 1})
    return booster


def alias_version(alias: str) -> int | None:
    """Registered version an alias points to, or None if unset/unreachable."""
    try:
        return int(_client().get_model_version_by_alias(MODEL_NAME, alias).version)
    except Exception:
        return None


def set_alias(alias: str, version: int) -> None:
    _client().set_registered_model_alias(MODEL_NAME, alias, str(version))


def delete_alias(alias: str) -> None:
    try:
        _client().delete_registered_model_alias(MODEL_NAME, alias)
    except Exception:
        pass  # alias already absent


def version_run_id(version: int) -> str:
    return _client().get_model_version(MODEL_NAME, str(version)).run_id


def load_version(version: int) -> xgb.Booster:
    """Download (once) and load a registered version."""
    target = CACHE_DIR / f"v{version}"
    found = next(target.rglob("model.json"), None) if target.exists() else None
    if found is None:
        import mlflow

        mv = _client().get_model_version(MODEL_NAME, str(version))
        local = mlflow.artifacts.download_artifacts(artifact_uri=mv.source, dst_path=str(target))
        found = next(Path(local).rglob("model.json"))
    return booster_from(found)


def load_local_champion() -> tuple[xgb.Booster, str]:
    """Fallback used when MLflow is unreachable: models/champion/."""
    meta = json.loads((CHAMPION_DIR / "metadata.json").read_text())
    return booster_from(CHAMPION_DIR / "model.json"), meta["model_version"]


def load_reference(version: int) -> dict:
    """Reference distribution logged with the run that produced `version`."""
    import mlflow

    path = mlflow.artifacts.download_artifacts(
        run_id=version_run_id(version), artifact_path="reference.json",
        dst_path=str(CACHE_DIR / f"ref-v{version}"))
    return json.loads(Path(path).read_text())
