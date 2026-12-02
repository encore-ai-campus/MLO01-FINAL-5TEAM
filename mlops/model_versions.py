"""Publish a verified model pointer, then reconcile MLflow's production alias."""
import argparse
from datetime import datetime
import json
import os
import re

from ml.conversion_model.models.logistic.bundle_registry import encode, object_bytes
from ml.trial_registry import (
    MODEL_KEYS, REGISTRY_NAMES, candidate_lock, digest, put_once, read_trial,
)


def relation_ready(relation):
    import psycopg
    with psycopg.connect(os.environ["REC_POSTGRES_DSN"]) as db:
        row = db.execute(
            """SELECT state, source_sha256, expected_rows, train_cutoff_at
               FROM rec.recommendation_relation_version WHERE retriever_version = %s""",
            (relation["retriever_version"],),
        ).fetchone()
    return row == ("ready", relation["relation_csv_sha256"], relation["relation_rows"],
                   datetime.fromisoformat(relation["train_cutoff_at"]))


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value) or value in (".", ".."):
        raise ValueError("Invalid run or trial identifier")
    return value


def optional_object(s3, bucket, key):
    try:
        return object_bytes(s3, bucket, key)
    except s3.exceptions.ClientError as error:
        if error.response["Error"]["Code"] in {"NoSuchKey", "NotFound", "404"}:
            return None, None
        raise


def feature(pointer, name):
    field = "input_version" if name == "conversion_model" else "feature_schema_version"
    value = pointer["settings"][field]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing online feature definition")
    return value


class ModelPublisher:
    def __init__(self, s3, registry, bucket, prefix, name):
        self.s3, self.registry, self.bucket = s3, registry, bucket
        self.name = MODEL_KEYS.get(name, name)
        self.registered = REGISTRY_NAMES[self.name]
        self.root = f"{prefix.strip('/')}/{self.name}"
        self.key = f"{self.root}/current.json"
        self.version_field = f"{self.name}_version"

    def verified_candidate(self, trial_id):
        root = f"trials/{identifier(trial_id)}/{self.name}"
        pointer = json.loads(object_bytes(self.s3, self.bucket, f"{root}/current.json")[0])
        marker = json.loads(object_bytes(self.s3, self.bucket, f"{root}/candidate-verified.json")[0])
        unsigned = {k: v for k, v in pointer.items() if k != "transition_id"}
        if (marker != {"models_uri": f"models:/{self.registered}/{pointer['mlflow_version']}",
                       "transition_id": digest(encode(unsigned))}
                or marker["transition_id"] != pointer["transition_id"]):
            raise ValueError("Trial verification record differs from the candidate pointer")
        return pointer

    def current(self):
        return json.loads(object_bytes(self.s3, self.bucket, self.key)[0])

    def check_bundle(self, pointer):
        if pointer["mlflow_model"] != self.registered:
            raise ValueError("Pointer belongs to another model")
        version = self.registry.get_model_version(self.registered, pointer["mlflow_version"])
        expected = {"bundle_sha256": pointer["bundle_sha256"], "feature_version": feature(pointer, self.name),
                    "deploy_version": pointer[self.version_field]}
        if version.status != "READY" or any(version.tags.get(k) != v for k, v in expected.items()):
            raise ValueError("Pointer does not match a ready registered version")
        read_trial(self.s3, self.bucket, pointer, relation_ready)

    def sync_alias(self, pointer):
        number = str(pointer["mlflow_version"])
        aliases = self.registry.get_registered_model(self.registered).aliases
        if str(aliases.get("production")) != number:
            self.registry.set_registered_model_alias(self.registered, "production", number)
        actual = self.registry.get_model_version_by_alias(self.registered, "production")
        if str(actual.version) != number or actual.tags.get("deploy_version") != pointer[self.version_field]:
            raise RuntimeError("Production alias still differs from current.json. Retry reconciliation.")

    def release_owned_candidate(self, trial_id, deploy):
        # Caller owns the model lock. A later candidate may already await review.
        registered = self.registry.get_registered_model(self.registered)
        alias = registered.aliases.get("candidate")
        if alias is not None:
            version = self.registry.get_model_version(self.registered, alias)
            owner = version.tags.get("trial_id") or registered.tags.get("isolated_trial")
            if owner == trial_id and version.tags.get("deploy_version") == deploy:
                self.registry.delete_registered_model_alias(self.registered, "candidate")

    def finish(self, intent, pointer, op):
        self.sync_alias(pointer)
        if intent["action"] == "promote":
            self.release_owned_candidate(intent["trial_id"], pointer[self.version_field])
        elif intent["action"] == "rollback":
            self.release_owned_candidate(intent["run_id"], intent["expected"])
        put_once(self.s3, self.bucket, f"{op}/completed.json", encode(intent))
        return pointer

    def change(self, action, run_id, expected, *, trial_id=None, live_feature=None, target_version=None):
        identifier(run_id)
        if action not in {"promote", "rollback", "reconcile"} or (action == "promote") != bool(trial_id):
            raise ValueError("Promotion requires a verified trial. Rollback uses the saved previous pointer.")
        with candidate_lock(self.bucket, self.registered, run_id):
            raw, etag = optional_object(self.s3, self.bucket, self.key)
            current = json.loads(raw) if raw is not None else {}
            version = current.get(self.version_field)
            if action == "reconcile":
                if raw is None or version != expected:
                    raise ValueError("Expected current version differs")
                self.check_bundle(current)
                self.sync_alias(current)
                return current
            intent = {"action": action, "run_id": run_id, "expected": expected,
                      "trial_id": trial_id, "live_feature": live_feature, "target_version": target_version}
            op = f"{self.root}/operations/{identifier(run_id)}/{action}"
            receipt, _ = optional_object(self.s3, self.bucket, f"{op}/completed.json")
            if current.get("publication", {}).get("intent") == intent:
                # Covers a lost PUT response or a failure between pointer commit and alias update.
                self.check_bundle(current)
                return self.finish(intent, current, op)
            if receipt is not None or version != expected:
                raise ValueError("Stale operation or unexpected current version")
            if action == "promote":
                target = self.verified_candidate(trial_id)
                aliases = self.registry.get_registered_model(self.registered).aliases
                if raw is None and aliases.get("production") is not None:
                    raise ValueError("Cannot bootstrap an empty pointer over an existing production alias")
                if str(aliases.get("candidate")) != target["mlflow_version"]:
                    raise ValueError("The verified trial is no longer the registered candidate")
            else:
                previous = current.get("publication", {}).get("previous_key")
                if not previous:
                    raise ValueError("No previously active bundle")
                saved, _ = object_bytes(self.s3, self.bucket, previous)
                if previous != f"{self.root}/history/{digest(saved)}.json":
                    raise ValueError("Invalid rollback history")
                target = json.loads(saved)
                if feature(current, self.name) != feature(target, self.name):
                    raise ValueError("Rollback blocked: different online feature definition")
            if target_version is not None and target[self.version_field] != target_version:
                raise ValueError("Verified bundle differs from the requested deployment version")
            if not live_feature or live_feature != feature(target, self.name):
                raise ValueError("Target differs from the live online feature definition")
            if target[self.version_field] == version:
                raise ValueError("Target is already current")
            self.check_bundle(target)
            previous_key = None
            if raw is not None:
                previous_key = f"{self.root}/history/{digest(raw)}.json"
                put_once(self.s3, self.bucket, previous_key, raw)
            put_once(self.s3, self.bucket, f"{op}/intent.json", encode(intent))
            target = {**target, "publication": {"intent": intent, "previous_key": previous_key}}
            condition = {"IfMatch": etag} if raw is not None else {"IfNoneMatch": "*"}
            self.s3.put_object(Bucket=self.bucket, Key=self.key, Body=encode(target),
                               ContentType="application/json", **condition)
            committed = json.loads(object_bytes(self.s3, self.bucket, self.key)[0])
            if committed != target:
                raise RuntimeError("Pointer changed during publication")
            return self.finish(intent, committed, op)


def configured_publisher(name):
    import boto3
    from mlflow import MlflowClient
    uri = os.environ["MLFLOW_TRACKING_URI"]
    return ModelPublisher(boto3.client("s3"), MlflowClient(tracking_uri=uri, registry_uri=uri),
                          os.environ["MODEL_BUCKET"], os.environ["MODEL_PREFIX"], name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["promote", "rollback", "reconcile"])
    parser.add_argument("--model", choices=REGISTRY_NAMES, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--expected-current", required=True, help="Active deployment version, or 'empty' for bootstrap")
    parser.add_argument("--trial-id")
    parser.add_argument("--live-feature")
    args = parser.parse_args()
    publisher = configured_publisher(args.model)
    result = publisher.change(args.action, args.run_id, None if args.expected_current == "empty" else args.expected_current,
                              trial_id=args.trial_id, live_feature=args.live_feature)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
