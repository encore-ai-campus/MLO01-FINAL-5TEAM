"""Preview a legacy cutoff link. Only an explicitly reviewed plan may be published."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from ml.conversion_model.models.logistic.bundle_registry import encode
from ml.retraining.airflow_tasks import cutoff_identity, legacy_replay_approval
from ml.retraining.steps import validate_training_input


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field in prepare evidence")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--legacy-key", required=True)
    parser.add_argument("--replay-run-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--prepared", required=True, type=Path,
                        help="JSON containing the full model request and validated selection")
    parser.add_argument("--publish-reviewed-sha256", metavar="DIGEST",
                        help="Publish only if bucket, key and approval still match this preview")
    args = parser.parse_args(argv)
    evidence = json.loads(args.prepared.read_bytes(), object_pairs_hook=_unique_object)
    if (not isinstance(evidence, dict) or set(evidence) != {"request", "selection"}
            or not all(isinstance(v, dict) for v in evidence.values())):
        raise ValueError("Expected the complete prepare request and selection")
    context, selected = evidence["request"], evidence["selection"]
    if (not re.fullmatch(r"[A-Za-z0-9_-]+", args.run_id) or context.get("run_id") != args.run_id
            or not context.get("targets") or not context.get("current_version")
            or not context.get("snapshot_id") or "code_version" not in context):
        raise ValueError("Expected the model gate context for the specified training run")
    bucket, key, frozen, replay = cutoff_identity(context, selected)
    if key != args.legacy_key or not replay or replay != args.replay_run_id:
        raise ValueError("Legacy key or replay identity differs from prepare evidence")
    validate_training_input(context, selected)

    import boto3
    from ml.trial_registry import object_bytes, put_once

    client = boto3.client("s3")
    raw, _ = object_bytes(client, bucket, key)
    target, payload = legacy_replay_approval(key, raw, frozen, selected, replay)
    plan = {"bucket": bucket, "key": target, "approval": json.loads(payload)}
    review = sha256(encode(plan)).hexdigest()
    status = "preview"
    if args.publish_reviewed_sha256 is not None:
        if review != args.publish_reviewed_sha256:
            raise ValueError("Preview changed; review the new plan before publishing")
        put_once(client, bucket, target, payload)
        if object_bytes(client, bucket, key)[0] != raw:
            raise ValueError("Legacy claim changed during publication; stop and inspect both records")
        status = "verified"
    print(json.dumps({**plan, "review_sha256": review, "status": status}, indent=2))


if __name__ == "__main__":
    main()
