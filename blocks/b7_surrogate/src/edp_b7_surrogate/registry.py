"""Register fitted surrogates in MLflow with their training-data version (plan Phase 5: "surrogates
registered in MLflow with training data versions").

The tracking store is a local folder (``<data dir>/mlflow``), never a network URI. MLflow 3 sends
usage telemetry by default and prints hints on import; both are switched off here before MLflow is
imported (``mlflow.telemetry.utils.is_telemetry_disabled`` reads ``MLFLOW_DISABLE_TELEMETRY`` and
``DO_NOT_TRACK``). The folder store is in maintenance mode in MLflow 3 and refuses to open unless
``MLFLOW_ALLOW_FILE_STORE`` is set; the database store would need SQLAlchemy, which the workspace does
not install, so the folder store is used with that opt-in.
"""

import os

# Before any ``import mlflow``: no telemetry, no import-time hints.
os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
os.environ["DO_NOT_TRACK"] = "true"
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

import pickle  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import warnings  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

EXPERIMENT = "edp-b7-surrogate"
_LOCK = threading.Lock()  # one block instance may register several envelopes; keep the store calls serial


@dataclass(frozen=True)
class Registration:
    registry_uri: str  # models:/<name>/<version>
    run_id: str
    tracking_uri: str


def telemetry_disabled() -> bool:
    from mlflow.telemetry.utils import is_telemetry_disabled

    return bool(is_telemetry_disabled())


def model_name(pack: str, load_case_id: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in f"{pack}-{load_case_id}")
    return f"edp-b7-{safe}"


def register(
    folder: Path,
    name: str,
    model: Any,
    params: dict[str, Any],
    metrics: dict[str, float],
    tags: dict[str, str],
) -> Registration:
    """Log a run with params, metrics, tags and the pickled model; register it as a model version."""
    from mlflow.exceptions import MlflowException
    from mlflow.tracking import MlflowClient

    folder.mkdir(parents=True, exist_ok=True)
    uri = folder.resolve().as_uri()
    with _LOCK, warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        client = MlflowClient(tracking_uri=uri, registry_uri=uri)
        exp = client.get_experiment_by_name(EXPERIMENT)
        exp_id = exp.experiment_id if exp else client.create_experiment(EXPERIMENT)
        run = client.create_run(exp_id, run_name=name, tags=tags)
        rid = run.info.run_id
        for k, v in params.items():
            client.log_param(rid, k, v)
        for k, v in metrics.items():
            client.log_metric(rid, k, float(v))
        with tempfile.TemporaryDirectory(prefix="edp-b7-model-") as tmp:
            path = Path(tmp) / "surrogate.pkl"
            path.write_bytes(pickle.dumps(model))
            client.log_artifact(rid, str(path), "model")
        client.set_terminated(rid)
        try:
            client.create_registered_model(name)
        except MlflowException as exc:
            if "RESOURCE_ALREADY_EXISTS" not in str(exc.error_code):
                raise
        version = client.create_model_version(name, f"runs:/{rid}/model", rid)
    return Registration(registry_uri=f"models:/{name}/{version.version}", run_id=rid, tracking_uri=uri)
