"""Pin closed November inputs while the replay generator remains alive."""

import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ml.retraining.replay_handoff import _TIMES
from ml.retraining.steps import delta_versions, utc

from data06.completion_guard import completion_document
from data06.export_retraining import check_audit, child, decode, identifier, read_audit
from data06.prepare_retraining import MONTH_END, same_run, stamp


def published_requests(inputs, run, env, fetch, s3):
    bucket = env["ML_QUALITY_BUCKET"]
    # The scheduled ML worker creates incoming/ only AFTER reading the export.
    # Discover the independently published quality receipts first.
    existing = sorted(child(inputs, "incoming").glob("*/common-request.json"))
    if existing:
        for file in existing:
            doc = decode(
                child(inputs, file.relative_to(inputs).as_posix()).read_bytes()
            )
            if not env.get("TRAINING_SOURCE") or stamp(doc["cutoff_utc"]) == MONTH_END:
                yield doc
        return
    if s3 is None:
        import boto3

        s3 = boto3.client("s3", endpoint_url=env.get("AWS_ENDPOINT_URL_S3"))
    for cutoff in (MONTH_END,) if env.get("TRAINING_SOURCE") else (*_TIMES, MONTH_END):
        train = (
            run
            if cutoff == MONTH_END
            else identifier(
                env.get("TRAIN_RUN_TEMPLATE", "{run}-{hour}").format(
                    run=run, hour=utc(cutoff).strftime("%Y%m%d%H")
                )
            )
        )
        matches = matching_audits(s3, bucket, fetch, train, (run, cutoff))
        if len(matches) != 1:
            raise ValueError(f"Expected one passing quality audit at {cutoff}")
        yield matches[0]


def build_plan(directory, replay, env, fetch=read_audit, s3=None):
    from data06.collect_retraining import line

    plan = auto_plan(directory, replay, env, fetch, s3)
    return save_plan(Path(directory).resolve(), plan["replay_run_id"], line(plan).encode())


def auto_plan(directory, replay, env, fetch=read_audit, s3=None):
    """Build the same pinned plan for the CLI and a read-only Airflow source mount."""
    from data06.collect_retraining import START

    root = Path(directory).resolve()
    run = identifier(replay)
    inputs = child(root, run)
    completion = child(inputs, "completion.json")
    closed = completion_document(completion)
    same_run(closed, run)
    if utc(closed["complete_before_utc"]) != utc(MONTH_END):
        raise ValueError("Expected a completed November boundary")
    audits, versions = audited_versions(inputs, run, env, fetch, s3)
    if (
        not {"silver_behavior", "bronze_feedback"} <= versions.keys()
        or "silver_behavior" not in closed["delta_versions"]
        or any(versions.get(k) != v for k, v in closed["delta_versions"].items())
    ):
        raise ValueError("Processing boundary and audits disagree")
    tables = {}
    for name in ("silver_behavior", "bronze_feedback"):
        location = env[name.upper() + "_URI"].replace("{run}", run)
        if not location.strip():
            raise ValueError("Missing Delta URI")
        tables[name] = {"uri": location, "version": versions[name]}
    plan = {
        "replay_run_id": run,
        "start": START,
        "request_mode": "ordered_view_prefix",
        "completion": str(completion),
        "delta_versions": versions,
        "audits": audits,
        "tables": tables,
        "sample": str(child(inputs, "sample/manifest.json")),
        "responses": str(child(inputs, "responses.jsonl")),
        "interest_batches": str(child(inputs, "interest_batches.json")),
        "permille": int(env["REPLAY_GENERATOR_PERMILLE"]),
    }
    if env.get("TRAINING_SOURCE"):
        from data06.split_retraining import plan_training

        plan.update(plan_training(env, run, fetch))
    if not 1 <= plan["permille"] <= 1000:
        raise ValueError("Invalid generator sample")
    return plan


def sampled(uid, permille):
    # Mirror replay_request_generator.replay_sample_user without importing the web service.
    uid = str(uid)
    if not uid.isascii() or not uid.isdecimal():
        raise ValueError("Invalid replay user")
    prefix = hashlib.sha256(uid.encode()).digest()[:8]
    return int.from_bytes(prefix, "big") % 1000 < permille


def reconcile_prefix(plan, table, root):
    from data06.collect_retraining import line, request_for

    pending = sampled_views(plan, table)
    expected = len(pending)
    target = root / "month-responses.jsonl"
    personal = 0
    seen = set()
    with Path(plan["responses"]).open("rb") as src, target.open("xb") as dst:
        for raw, record in complete_lines(src, plan["replay_run_id"]):
            event = pending.pop(record["event_id"], None)
            if (
                event is None
                or not record["request_id"]
                or record["request_id"] in seen
            ):
                raise ValueError("Unexpected or duplicate generator result")
            seen.add(record["request_id"])
            if record["http_status"] != 200 or not (
                (record["status"] == "ok" and record["is_fallback"] is False)
                or (record["status"] == "fallback" and record["is_fallback"] is True)
            ):
                raise ValueError("Failed generator response")
            request_for(event, record, 0, ())
            personal += record["status"] == "ok"
            dst.write(raw)
    if pending or not personal:
        raise ValueError(f"Incomplete November responses: {len(pending)} pending")
    receipt = {
        "replay_run_id": plan["replay_run_id"],
        "complete_before_utc": MONTH_END,
        "summary": {"zero_failures": True},
        "reconciliation": {
            "reconciled": True,
            "jsonl_line_count": expected,
            "personalized_records": personal,
        },
    }
    (root / "month-reconciliation.json").write_text(line(receipt), encoding="utf8")
    return target, receipt


def matching_audits(s3, bucket, fetch, train, context):
    run, cutoff = context
    prefix = f"quality/{train}/"
    matches = []
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix
    ):
        for item in page.get("Contents", []):
            key = item["Key"]
            if not key.startswith(prefix) or not key.endswith(".json"):
                continue
            audit = decode(fetch(f"s3://{bucket}/{key}"))
            if audit.get("status") != "pass":
                continue
            snapshot = identifier(audit["snapshot_id"])
            attempt = audit["attempt"]
            if key != f"{prefix}{snapshot}/{attempt}.json" or audit["run_id"] != train:
                raise ValueError("Unexpected audit object")
            matches.append(
                {
                    "replay_run_id": run,
                    "run_id": train,
                    "cutoff_utc": cutoff,
                    "snapshot_id": snapshot,
                    "audit_attempt": attempt,
                    "delta_versions": delta_versions(audit),
                }
            )
    return matches


def audit_ref(doc, run, audits, bucket, fetch):
    same_run(doc, run)
    cutoff = stamp(doc["cutoff_utc"])
    if cutoff in audits or cutoff not in (*_TIMES, MONTH_END):
        raise ValueError("Unexpected or duplicate cutoff")
    train = identifier(doc["run_id"])
    snapshot = identifier(doc["snapshot_id"])
    if (train == run) != (cutoff == MONTH_END) or any(
        a["run_id"] == train or a["snapshot_id"] == snapshot for a in audits.values()
    ):
        raise ValueError("Reused audit identity")
    attempt = doc["audit_attempt"]
    if type(attempt) is not int or attempt <= 0:
        raise ValueError("Bad audit attempt")
    uri = f"s3://{bucket}/quality/{train}/{snapshot}/{attempt}.json"
    raw = fetch(uri)
    audit = decode(raw)
    if (
        audit.get("replay_run_id", run) != run
        or stamp(audit.get("cutoff_utc", cutoff)) != cutoff
    ):
        raise ValueError("Foreign audit or cutoff")
    check_audit(doc, audit, train, attempt)
    return cutoff, {
        "run_id": train,
        "snapshot_id": snapshot,
        "attempt": attempt,
        "uri": uri,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def audited_versions(inputs, run, env, fetch, s3):
    audits = {}
    versions = None
    bucket = env["ML_QUALITY_BUCKET"]
    if not bucket or any(c in bucket for c in "/?#@:"):
        raise ValueError("Invalid audit bucket")
    for doc in published_requests(inputs, run, env, fetch, s3):
        cutoff, ref = audit_ref(doc, run, audits, bucket, fetch)
        pins = delta_versions(doc)
        if versions is not None and versions != pins:
            raise ValueError("Different Delta pins across cutoffs")
        versions = pins
        audits[cutoff] = ref
    if set(audits) != (
        {MONTH_END} if env.get("TRAINING_SOURCE") else {*_TIMES, MONTH_END}
    ):
        raise ValueError("Missing cutoff request")
    return audits, versions


def save_plan(root, run, content):
    folder = child(root, "plans")
    folder.mkdir(exist_ok=True)
    target = child(folder, run + ".json")
    with TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / "plan"
        staged.write_bytes(content)
        try:
            os.link(staged, target)
        except FileExistsError:
            if target.read_bytes() != content:
                raise FileExistsError("Conflicting replay plan") from None
    return target


def sampled_views(plan, table):
    from data06.collect_retraining import stream

    permille = plan["permille"]
    if type(permille) is not int or not 1 <= permille <= 1000:
        raise ValueError("Invalid generator sample")
    pending = {}
    for event in stream(table):
        if event["event_type"] == "view" and sampled(event["user_id"], permille):
            if event["event_id"] in pending:
                raise ValueError("Duplicate eligible event")
            pending[event["event_id"]] = event
    return pending


def complete_lines(src, run):
    remaining = os.fstat(src.fileno()).st_size
    while remaining:
        raw = src.readline(remaining)
        if not raw:
            raise ValueError("Generator file truncated")
        remaining -= len(raw)
        if not raw.endswith(b"\n"):
            break  # In-flight append. All expected November IDs must still match.
        record = decode(raw)
        same_run(record, run)
        if utc(record["occurred_at"]) >= utc(MONTH_END):
            continue
        yield raw, record
