"""HTTP readiness probe using the actual serving bundle and a fixed prediction input."""
import json
import os
from typing import Literal

import boto3
from fastapi import FastAPI

from ml.conversion_model.models.logistic.bundle_registry import object_bytes
from ml.trial_registry import probe_score, read_trial
from mlops.model_versions import relation_ready

app = FastAPI(title="Model serving version check")


@app.get("/internal/model-version/{name}")
def serving_version(name: Literal["rec_model", "conversion_model"]):
    s3 = boto3.client("s3")
    bucket = os.environ["MODEL_BUCKET"]
    key = f"{os.environ['MODEL_PREFIX'].strip('/')}/{name}/current.json"
    raw, _ = object_bytes(s3, bucket, key)
    pointer = json.loads(raw)
    model = read_trial(s3, bucket, pointer, relation_ready)
    version = model.deploy_version if name == "conversion_model" else pointer["rec_model_version"]
    response = {f"{name}_version": version, "bundle_sha256": pointer["bundle_sha256"],
                "probe_score": probe_score(name, model)}
    if name == "rec_model":
        response["retriever_version"] = pointer["settings"]["retriever_version"]
    return response
