"""Local report for the November replay. Never train or publish a model."""

import argparse
import json
from pathlib import Path

from ml.conversion_model.evaluation.replay import purchase_report
from ml.conversion_model.storage import digest, staging_directory
from ml.rec_model.evaluation.replay import recommendation_report
from ml.retraining.steps import utc


def _rows(path, expected):
    if type(expected) is not int or expected <= 0:
        raise ValueError("Expected a positive source row count")
    count = 0
    if path.suffix == ".parquet":
        from pyarrow.parquet import ParquetFile
        with ParquetFile(path) as table:
            for batch in table.iter_batches(batch_size=8192):
                count += len(batch)
                yield from batch.to_pylist()
    elif path.suffix == ".jsonl":
        with path.open("rb") as stream:
            for line in stream:
                count += 1
                yield json.loads(line)
    else:
        raise ValueError("Expected JSONL or Parquet input")
    if count != expected:
        raise ValueError(f"Source row count differs for {path.name}")


def evaluate_replay(manifest, expected_sha256):
    """Pin the original bytes before and after joining the individual serving results."""
    manifest = Path(manifest)
    if digest(manifest) != expected_sha256:
        raise ValueError("Replay manifest checksum differs")
    plan = json.loads(manifest.read_bytes())
    run = plan["replay_run_id"]
    period = tuple(map(utc, plan["period_utc"]))
    if (not isinstance(run, str) or not run.strip()
            or period != (utc("2019-11-01T00:00:00Z"), utc("2019-12-01T00:00:00Z"))):
        raise ValueError("Use one full November replay, never a rehearsal subset or the December holdout")
    files = plan["inputs"]
    if set(files) != {"recommendations", "recommendation_truth", "prediction_labels"}:
        raise ValueError("Supply the recommendation log, truth and prediction labels")
    paths = {name: manifest.parent / ref["path"] for name, ref in files.items()}
    if (paths["prediction_labels"].suffix != ".parquet"
            or any(paths[k].suffix != ".jsonl" for k in ("recommendations", "recommendation_truth"))):
        raise ValueError("Expected recommendation JSONL files and the team's prediction-label Parquet")

    def verify():
        for name, path in paths.items():
            if digest(path) != files[name]["sha256"]:
                raise ValueError(f"Replay input checksum differs for {name}")

    verify()
    rows = {name: _rows(path, files[name]["rows"]) for name, path in paths.items()}
    rec = recommendation_report(rows["recommendations"], rows["recommendation_truth"],
                                replay_run_id=run, period=period, period_seconds=plan.get("period_seconds"),
                                compare_baselines=plan.get("compare_baselines", False))
    purchase = purchase_report(rows["prediction_labels"], replay_run_id=run, period=period)
    if digest(manifest) != expected_sha256:
        raise ValueError("Replay manifest changed during evaluation")
    verify()
    return {"replay_run_id": run, "period_utc": plan["period_utc"], "manifest_sha256": expected_sha256,
            "inputs": {key: {"rows": info["rows"], "sha256": info["sha256"]} for key, info in files.items()},
            "comparison_requested": plan.get("compare_baselines", False),
            "recommendation": rec, "conversion": purchase}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new report path")
    result = evaluate_replay(args.manifest, args.sha256)
    with staging_directory(args.output.parent) as stage:
        file = stage / "report.json"
        file.write_bytes((json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
        args.output.hardlink_to(file)
    print(digest(args.output))


if __name__ == "__main__":
    main()
