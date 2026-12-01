"""Run from the disposable version_stack.yaml environment; all assertions use live services."""
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import lightgbm as lgb
import numpy as np
import psycopg
from botocore.exceptions import ClientError
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, SCHEMAS
from ml.trial_registry import (
    digest, encode, object_bytes, recommendation_contract, register_trial,
)
from mlops.model_versions import configured_publisher, relation_ready


def register(publisher, experiment, folder, number, schema, relation, trial=None):
    name = publisher.name
    trial = trial or f"check-{name}-{number}"
    deploy = f"{'rec' if name == 'rec_model' else 'conversion'}-2026.12.01-{number}"
    receipt = dict(deploy_version=deploy, feature_version=schema, dataset_version="generated",
                   sample_version="synthetic", input_tables={"events": 0}, code_version="1" * 40,
                   train_cutoff_at="2019-10-31T23:59:00Z", metrics={"smoke_score": 1.0})
    if name == "conversion_model":
        scaled, columns = SCHEMAS[MODEL_FORMAT]
        raw = encode(dict(version=MODEL_FORMAT, scaled_columns=scaled, columns=columns,
                          mean=[0] * len(scaled), scale=[1] * len(scaled),
                          coefficients=[0] * len(columns), intercept=-number))
        (folder / "logistic.json").write_bytes(raw)
        (folder / "report.json").write_bytes(encode(dict(
            input_version=schema, files_sha256={"logistic.json": digest(raw)}, sample={"version": "synthetic"})))
    else:
        features, prices = recommendation_contract()
        x = np.random.default_rng(1).random((40, len(features)))
        dataset = lgb.Dataset(x, label=x[:, 0] + number, feature_name=features)
        booster = lgb.train({"objective": "regression", "verbosity": -1, "num_threads": 1,
                             "min_data_in_leaf": 2}, dataset, num_boost_round=2)
        raw = booster.model_to_string().encode()
        (folder / "ranker.txt").write_bytes(raw)
        (folder / "policy.json").write_bytes(b"{}")
        (folder / "price-model.json").write_bytes(encode(dict(
            features=features, price_policy=prices, checksums={"ranker.txt": digest(raw), "policy.json": digest(b"{}")},
            training_input={"team_sample": {"version": "synthetic"}}, input_code_version=schema)))
    receipt["model_sha256"] = digest(raw)
    register_trial(publisher.s3, publisher.bucket, trial, publisher.registry, experiment, name, folder,
                   receipt, relation=relation, relation_status=relation_ready, shared=True)
    return trial, deploy


def observe(publisher, step, expected):
    name = publisher.name
    with urlopen(f"http://api:8000/internal/model-version/{name}", timeout=30) as response:
        api = json.load(response)
    version = publisher.registry.get_model_version_by_alias(publisher.registered, "production")
    pointer = json.loads(object_bytes(publisher.s3, publisher.bucket, publisher.key)[0])
    assert api[publisher.version_field] == pointer[publisher.version_field] == version.tags["deploy_version"] == expected
    assert api["bundle_sha256"] == pointer["bundle_sha256"] == version.tags["bundle_sha256"]
    assert str(version.version) == pointer["mlflow_version"] and np.isfinite(api["probe_score"])
    print(json.dumps(dict(model=name, step=step, api=api, production=str(version.version),
                          deploy=version.tags["deploy_version"])), flush=True)


def check(p, exp, folder, relation):
    v1, v2 = "online-v1", "online-v2"
    trial1, old = register(p, exp, folder, 1, v1, relation)
    p.change("promote", "initial", None, trial_id=trial1, live_feature=v1)
    observe(p, "bootstrap", old)
    trial2, new = register(p, exp, folder, 2, v1, relation)
    s3 = p.s3
    before = object_bytes(s3, p.bucket, p.key)

    def force_stale_etag(params, **kwargs):
        if params["Key"] == p.key:
            params["IfMatch"] = '"00000000000000000000000000000000"'

    event = "before-parameter-build.s3.PutObject"
    s3.meta.events.register(event, force_stale_etag)
    try:
        p.change("promote", "switch", old, trial_id=trial2, live_feature=v1)
    except ClientError as error:
        if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
    else:
        raise AssertionError("S3 accepted a stale pointer write")
    finally:
        s3.meta.events.unregister(event, force_stale_etag)
    assert object_bytes(s3, p.bucket, p.key) == before
    observe(p, "S3 rejected PUT (HTTP 412)", old)
    p.change("promote", "switch", old, trial_id=trial2, live_feature=v1)
    observe(p, "promote", new)
    # Simulate an interruption after the pointer commit by moving the test alias back.
    p.registry.set_registered_model_alias(p.registered, "production", "1")
    p.change("promote", "switch", old, trial_id=trial2, live_feature=v1)
    observe(p, "retry repairs alias", new)
    # Kill a real lock owner without unwinding its context, then roll back.
    script = ("import sys,time; from ml.trial_registry import candidate_lock\n"
              "with candidate_lock(*sys.argv[1:]):\n print('locked', flush=True); time.sleep(60)")
    with subprocess.Popen([sys.executable, "-c", script, p.bucket, p.registered, "interrupted"],
                          stdout=subprocess.PIPE, text=True) as owner:
        try:
            assert owner.stdout.readline().strip() == "locked"
        finally:
            owner.kill()
            owner.wait(timeout=10)
    p.change("rollback", "recover", new, live_feature=v1)
    observe(p, "rollback", old)
    trial3, changed = register(p, exp, folder, 3, v2, relation)
    p.change("promote", "schema-upgrade", old, trial_id=trial3, live_feature=v2)
    before = object_bytes(s3, p.bucket, p.key)
    try:
        p.change("rollback", "refuse", changed, live_feature=v2)
    except ValueError as error:
        if "different online feature definition" not in str(error):
            raise
    else:
        raise AssertionError("Incompatible rollback was accepted")
    assert object_bytes(s3, p.bucket, p.key) == before
    observe(p, "incompatible rollback blocked", changed)


def main():
    if (os.environ.get("MLFLOW_TRACKING_URI"), os.environ.get("AWS_ENDPOINT_URL_S3")) != (
            "http://registry:5000", "http://objects:9000"):
        raise SystemExit("Run inside the isolated version check stack")
    publisher = configured_publisher("rec_model")
    publisher.s3.create_bucket(Bucket=publisher.bucket)
    experiment = publisher.registry.create_experiment("two-model-transition")
    relation = dict(retriever_version="test-rel", relation_rows=1, relation_csv_sha256=digest(b"1,2,0.5,1\n"),
                    data_cutoff_at="2019-11-01T00:00:00Z", train_cutoff_at="2019-10-31T23:59:00Z")
    with psycopg.connect(os.environ["REC_POSTGRES_DSN"]) as db:
        db.execute("INSERT INTO rec.recommendation_relation_version VALUES (%s,'ready',%s,1,%s)",
                   (relation["retriever_version"], relation["relation_csv_sha256"], relation["train_cutoff_at"]))
        db.execute("INSERT INTO rec.item_neighbor VALUES ('test-rel',1,2,0.5,1)")
    for name in ("conversion_model", "rec_model"):
        with TemporaryDirectory() as folder:
            check(configured_publisher(name), experiment, Path(folder), relation)


if __name__ == "__main__":
    main()
