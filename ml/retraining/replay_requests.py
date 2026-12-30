"""Publish one immutable input for the replay request partitioner, without training."""

import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ml.rec_model.input_contract import team_users
from ml.retraining.cutoff_inputs import digest, scoped_path, verified_file
from ml.retraining.recommendation_inputs import FrozenRecommendationInputs, instant
from ml.retraining.request_pool import requests
from reco.replay_resume import unique_object


_FILES = ("events", "sessions", "purchases", "snapshot", "sample_manifest", "neighbors")
_POOL = "requests.review.jsonl"


def _path(ref):
    path = verified_file(ref)
    if path.resolve() != path:
        raise ValueError("Redirected replay input")
    return path


def _sample(ref):
    path = _path(ref)
    tiers = json.loads(path.read_bytes(), object_pairs_hook=unique_object)["tiers"]
    for tier in tiers:
        if tier["basis_points"] == 200:
            users = path.parent / tier["users_file"]
            if not users.resolve().is_relative_to(path.parent) or users.resolve() != users:
                raise ValueError("Unexpected sample path")
    return team_users(path)


def _inputs(ref, run, root):
    path = _path(ref)
    spec = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    if not re.fullmatch("[a-zA-Z0-9_-]+", run) or spec["replay_run_id"] != run or spec.get("fixture_only"):
        raise ValueError("Wrong replay identity")
    for key in _FILES:
        _path(spec[key])
    if spec["purchase_exclusion_days"] != 30:
        raise ValueError("Unexpected purchase exclusion period")
    reader = FrozenRecommendationInputs(path, ref["sha256"], root)
    if reader.spec != spec:
        raise ValueError("Changed replay specification")
    return reader


def _context(inputs):
    spec = inputs.spec
    snapshot = inputs.read_json(spec["snapshot"])
    users, identity, _ = _sample(spec["sample_manifest"])
    expected = dict(source="replay", replay_run_id=spec["replay_run_id"], snapshot_id=spec["snapshot_id"],
                    sample=identity, input_version="sequence-input-v1", label_version="purchase-label-v3")
    if not spec["snapshot_id"] or snapshot.get("fixture_only") or any(snapshot[k] != v for k, v in expected.items()):
        raise ValueError("Unexpected snapshot, version or sample")
    period = instant(snapshot["observation_start_utc"]), instant(snapshot["complete_before_utc"])
    if period != (instant("2019-11-01T00:00:00Z"), instant("2019-12-01T00:00:00Z")):
        raise ValueError("Expected complete monthly observation with prior history")
    return users, period, "cf-" + spec["neighbors"]["sha256"][:20]


def _write(stage, stream, run, checksum):
    total = positive = 0
    with (stage / _POOL).open("xb") as dest:
        for row in stream:
            dest.write((json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode())
            total += 1
            positive += bool(row["eligible_purchase_ids"])
    if not total:
        raise ValueError("No confirmed recommendation requests")
    return dict(replay_run_id=run, manifest_sha256=checksum, rows=total, with_truth=positive,
                sha256=digest(stage / _POOL))


def _existing(output, run, checksum):
    receipt = output / "receipt.json"
    pool = output / _POOL
    if any(p.is_symlink() or not p.is_file() for p in (receipt, pool)):
        raise ValueError("Incomplete replay output")
    result = json.loads(receipt.read_bytes(), object_pairs_hook=unique_object)
    if (result["replay_run_id"] != run or result["manifest_sha256"] != checksum
            or result["sha256"] != digest(pool)):
        raise ValueError("Conflicting replay output")
    return result


def generate(manifest, replay_run_id, output):
    """Call after monthly close and before data export. Never replace a previous pool."""
    output = scoped_path(output)
    if output.resolve() != output or not output.parent.is_dir():
        raise ValueError("Unexpected output directory")
    inputs = _inputs(manifest, replay_run_id, output.parent)
    context = _context(inputs)
    checksum = manifest["sha256"]
    if output.exists():
        return _existing(output, replay_run_id, checksum)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "pool"
        stage.mkdir()
        result = _write(stage, requests(inputs, *context), replay_run_id, checksum)
        _inputs(manifest, replay_run_id, output.parent)
        _sample(inputs.spec["sample_manifest"])
        (stage / "receipt.json").write_bytes((json.dumps(result, sort_keys=True) + "\n").encode())
        stage.rename(output)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--replay-run-id", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    ref = dict(path=args.manifest, sha256=args.sha256)
    print(json.dumps(generate(ref, args.replay_run_id, args.output), sort_keys=True))


if __name__ == "__main__":
    main()
