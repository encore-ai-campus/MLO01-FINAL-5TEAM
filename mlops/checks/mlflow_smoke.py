"""Register and reload a small model generated from synthetic data."""

import argparse
import os
from datetime import datetime, timezone

import mlflow
import mlflow.sklearn
import pandas as pd
from mlflow import MlflowClient
from sklearn.dummy import DummyRegressor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-version", required=True, help="Git commit of this check")
    args = parser.parse_args()

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    mlflow.set_experiment("rec_infra_smoke")
    model_name = "rec_infra_smoke"
    now = datetime.now(timezone.utc)
    inputs = pd.DataFrame({"value": [0, 1]})
    model = DummyRegressor().fit(inputs, [2, 2])

    with mlflow.start_run() as run:
        info = mlflow.sklearn.log_model(model, name="model", input_example=inputs)
        tags = {
            "deploy_version": f"smoke-{now:%Y.%m.%d}-{int(now.timestamp())}",
            "feature_version": "smoke-1",
            "dataset_version": "synthetic-1",
            "train_cutoff_at": now.isoformat().replace("+00:00", "Z"),
            "code_version": args.code_version,
        }
        version = mlflow.register_model(info.model_uri, model_name, tags=tags)

    model_uri = f"models:/{model_name}/{version.version}"
    restored = mlflow.sklearn.load_model(model_uri)
    if restored.predict(inputs).tolist() != [2.0, 2.0]:
        raise RuntimeError(f"Unexpected prediction from {model_uri}")

    client = MlflowClient()
    saved = client.get_model_version(model_name, version.version)
    if any(saved.tags.get(key) != value for key, value in tags.items()):
        raise RuntimeError(f"Missing or incorrect version tags on {model_uri}")
    client.set_registered_model_alias(model_name, "candidate", version.version)
    if client.get_model_version_by_alias(model_name, "candidate").version != version.version:
        raise RuntimeError(f"Candidate alias did not resolve to {model_uri}")

    print(f"PASS {model_uri} run_id={run.info.run_id} artifact_uri={info.artifact_path}")


if __name__ == "__main__":
    main()
