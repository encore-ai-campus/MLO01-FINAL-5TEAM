"""Run the existing shared checks and bind immutable official Parquet to the ML gate.

No Delta source version is invented. This explicit demo path does not publish an
audit or change the shared DAG; ordinary replay inputs retain their Delta gate.
"""
import argparse
from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sys


FORMAT = "official-parquet-quality-v1"
CHECKER_FILES = ("data09/daily_quality_batch.py", "data09/quality_gate.py",
                 "data09/quality_summary.py", "data09/events_contract.yaml",
                 "data09/required_event_checks.txt", "data09/local-limits.json",
                 "data09/verify_tools.py", "data06/event_schema.py")


def checksum(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def text_checksum(path):
    return sha256(Path(path).read_text(encoding="utf-8").replace("\r\n", "\n").encode()).hexdigest()


def read_artifact(ref):
    if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
        raise ValueError("Expected an input path and SHA-256")
    path = Path(ref["path"])
    if checksum(path) != ref["sha256"]:
        raise ValueError(f"Quality input checksum differs: {path.name}")
    return path


def json_write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def source_identity(files):
    if (not isinstance(files, dict) or not files or any(
            not isinstance(name, str) or Path(name).name != name
            or not isinstance(value, str) or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value) for name, value in files.items())):
        raise ValueError("Expected immutable source filenames and SHA-256")
    return "parquet-" + sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def checker_metadata(root):
    root = Path(root)
    return {name: text_checksum(root / name) for name in CHECKER_FILES}


def shared_checker_root():
    """A local ML-only tree can explicitly reference the unchanged team checker checkout."""
    configured = os.environ.get("ML_SHARED_QUALITY_CHECKER_ROOT")
    return Path(configured) if configured else Path(__file__).resolve().parents[2] / "data-pipeline"


def days(period):
    from ml.retraining.steps import development_window, utc
    start, end = development_window(*map(utc, period))
    if any(value.hour or value.minute or value.second or value.microsecond for value in (start, end)):
        raise ValueError("Quality coverage requires complete UTC days")
    result = []
    current = start.date()
    while current < end.date():
        result.append(str(current))
        current += timedelta(days=1)
    return result


def checked_sources(spec):
    """Accept only byte-identical months listed in the supplied 2% release."""
    release_path = read_artifact(spec["official_release"])
    release = json.loads(release_path.read_bytes())
    if release.get("complete") is not True or type(release.get("modulus")) is not int or release["modulus"] != 50:
        raise ValueError("Expected the complete official 2% release")
    roster = release["user_file"]
    read_artifact({"path": str(release_path.parent / roster["file"]), "sha256": roster["sha256"]})
    sources, names = [], set()
    for item in spec["sources"]:
        path = read_artifact(item["artifact"])
        matches = [row for row in release["months"] if row["file"] == path.name
                   and row["sha256"] == item["artifact"]["sha256"]]
        if len(matches) != 1 or path.name in names:
            raise ValueError("Source is not one unique official month")
        names.add(path.name)
        coverage = days(item["period_utc"])
        # A quality report may not silently omit a day consumed by the ML input.
        sources.append({**item, "days": coverage, "declared_rows": matches[0]["sample_rows"]})
    if not sources:
        raise ValueError("No official Parquet sources")
    return sources


def validate_rows(rows, required, limits):
    expected = set(required) | set(limits)
    ids = [row["check_id"] for row in rows]
    if len(ids) != len(set(ids)) or set(ids) != expected:
        raise ValueError("Required shared checks missing, duplicated or unexpected")
    for row in rows:
        name, result = row["check_id"], row["result"]
        if name in required:
            if result != "pass" or row["severity"] != "block":
                raise ValueError("Required shared check failed")
        else:
            import math
            rule, value = limits[name], row["measurement"]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError("Invalid distribution measurement")
            outcome = "pass" if value is not None and value <= rule["max"] else (
                "warning" if rule["severity"] == "warning" else "violation")
            if (result != outcome or result not in ("pass", "warning")
                    or row["severity"] != rule["severity"]):
                raise ValueError("Shared distribution policy failed or changed")
    return len(rows)


def verify_receipt(ref, expected_files, *, checker_root=None):
    """Rehash actual sources, checker and every report before allowing input preparation."""
    path = read_artifact(ref)
    receipt = json.loads(path.read_bytes())
    root = Path(checker_root) if checker_root else shared_checker_root()
    if receipt.get("format") != FORMAT or receipt.get("checker") != checker_metadata(root):
        raise ValueError("Shared checker version differs from the quality receipt")
    required = set((root / "data09/required_event_checks.txt").read_text().split())
    limits = json.loads((root / "data09/local-limits.json").read_bytes())
    actual_files = {Path(item["artifact"]["path"]).name: item["artifact"]["sha256"] for item in receipt["sources"]}
    if actual_files != expected_files or receipt.get("snapshot_id") != source_identity(actual_files):
        raise ValueError("Quality receipt describes different official Parquet files")
    sources = checked_sources(receipt)
    count = 0
    for item in sources:
        reports = item["reports"]
        if [r["scope"] for r in reports] != ["full_file", *item["days"]]:
            raise ValueError("Quality coverage missing or duplicated")
        for record in reports:
            report = json.loads(read_artifact(record["artifact"]).read_bytes())
            if (report.get("scope") != record["scope"] or report.get("source_sha256") != item["artifact"]["sha256"]
                    or report.get("run_id") != receipt["run_id"]
                    or report.get("downstream_allowed") is not True):
                raise ValueError("Quality report identity or successful execution missing")
            count += validate_rows(report["check_rows"], required, limits)
            if record["scope"] == "full_file" and report.get("rows") != item["declared_rows"]:
                raise ValueError("Official Parquet row count differs")
    if receipt.get("downstream_allowed") is not True or receipt.get("evaluated_checks") != count:
        raise ValueError("Quality receipt missing, failed or incomplete")
    return receipt


def gate_audit(request, *, checker_root=None):
    """Produce the gate's audit shape only after verifying the real checker receipts."""
    if (request.get("mode") != "demo" or request.get("input_format") != FORMAT
            or request.get("delta_versions") not in (None, {})
            or request.get("snapshot_id") != source_identity(request.get("source_files"))):
        raise ValueError("Expected an explicit demo official Parquet source")
    receipt = verify_receipt(request["quality_receipt"], request["source_files"], checker_root=checker_root)
    from ml.retraining.steps import utc
    train, valid, evaluation = (tuple(map(utc, request[key])) for key in
                               ("training_period_utc", "validation_period_utc", "evaluation_period_utc"))
    if not train[1] <= valid[0] < valid[1] <= utc(request["cutoff_utc"]) <= evaluation[0]:
        raise ValueError("Checked official ML periods overlap or differ from the cutoff")
    # Ensure all fit/validation/evaluation days are covered; historical context can be wider.
    coverage = {day for source in receipt["sources"] for day in days(source["period_utc"])}
    for key in ("training_period_utc", "validation_period_utc", "evaluation_period_utc"):
        if not set(days(request[key])) <= coverage:
            raise ValueError("ML period is outside checked official Parquet coverage")
    count = receipt["evaluated_checks"]
    return {"run_id": request["run_id"], "snapshot_id": request["snapshot_id"],
            "status": "pass", "downstream_allowed": True, "evaluated_checks": count,
            "passed_checks": count, "failed_checks": 0, "quality_receipt": request["quality_receipt"]}


def execute(spec, checker_root, output):
    """Orchestrate existing functions without duplicating data-owner SQL or policies."""
    import re
    from time import perf_counter
    from threading import Event, Thread
    root, output = Path(checker_root).resolve(), Path(output).resolve()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", spec["run_id"]):
        raise ValueError("Invalid quality run ID")
    sources = checked_sources(spec)
    before = checker_metadata(root)
    output.mkdir(parents=True, exist_ok=False)
    sys.path[:0] = [str(root / "data09"), str(root / "data06")]
    import daily_quality_batch as shared
    from pyspark.sql import functions as F
    from quality_summary import load_distribution_limits
    limits = load_distribution_limits(root / "data09/local-limits.json")
    spark = shared.spark_session(output)
    spark.sparkContext.setLogLevel("ERROR")
    samples, done = [], Event()
    sampler = Thread(target=shared.peak_process_tree, args=(done, samples))
    sampler.start()
    started, records, allowed = perf_counter(), [], True
    try:
        for index, item in enumerate(sources):
            frame = shared.legacy_event_columns(spark.read.parquet(str(read_artifact(item["artifact"])))).persist()
            item["reports"] = []
            for scope in ["full_file", *item["days"]]:
                view = frame if scope == "full_file" else frame.where(
                    (F.col("event_time") >= F.lit(scope).cast("timestamp"))
                    & (F.col("event_time") < F.lit(str(date.fromisoformat(scope) + timedelta(days=1))).cast("timestamp")))
                begin = perf_counter()
                rows = shared.soda_rows(spark, view, root / "data09/events_contract.yaml")
                metrics = {}
                try:
                    metrics = shared.distribution(spark, view)
                    rows.extend(shared.distribution_rows(metrics, limits))
                except Exception as error:
                    rows.append(shared.check_row("distribution_execution", str(error), "successful distribution scan", "execution_error"))
                ok = shared.downstream_allowed(rows)
                allowed = allowed and ok
                report = {"run_id": spec["run_id"], "scope": scope, "source_sha256": item["artifact"]["sha256"],
                    "rows": metrics.get("event_count"), "elapsed_seconds": perf_counter()-begin,
                    "check_rows": [dict(zip(("check_id", "measurement", "failure_threshold", "result", "severity"),
                                      (row[0], json.loads(row[1]), *row[2:]))) for row in rows], "downstream_allowed": ok}
                target = output / f"source-{index}-{scope}.json"
                json_write(target, report)
                item["reports"].append({"scope": scope, "artifact": {"path": str(target), "sha256": checksum(target)}})
                records.extend((spec["run_id"] + f"-{index}-{scope}", 1, *row) for row in rows)
                print(json.dumps({"source": index, "scope": scope, "rows": report["rows"], "allowed": ok}), flush=True)
            frame.unpersist()
        shared.write_audit(spark, output / "quality_check_results", records)
    finally:
        done.set()
        sampler.join()
        spark.stop()
    if checker_metadata(root) != before:
        raise ValueError("Shared checker changed during quality execution")
    for item in sources:
        read_artifact(item["artifact"])
    receipt = {"format": FORMAT, "run_id": spec["run_id"], "official_release": spec["official_release"],
        "snapshot_id": source_identity({Path(s["artifact"]["path"]).name: s["artifact"]["sha256"] for s in sources}),
        "checker": before, "sources": sources, "elapsed_seconds": perf_counter()-started,
        "peak_process_tree_rss_bytes": max(samples, default=0), "evaluated_checks": len(records),
        "downstream_allowed": allowed, "actual_training_performed": False}
    json_write(output / "receipt.json", receipt)
    return allowed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--checker-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return int(not execute(json.loads(args.spec.read_bytes()), args.checker_root, args.output))


if __name__ == "__main__":
    raise SystemExit(main())
