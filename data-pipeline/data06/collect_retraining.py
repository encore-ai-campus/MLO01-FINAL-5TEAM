"""Collect a drained replay directly from pinned source tables and generator logs."""

from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import shutil

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from data06.completion_guard import completion_document, require_coverage
from data06.export_retraining import (
    child,
    decode,
    digest,
    identifier,
    json_rows,
    read_audit,
)
from data06.prepare_retraining import (
    MONTH_END,
    SHORT_START,
    TRAINING_RUN,
    same_run,
    stamp,
)
from libs.features.purchase_sequence import sequence_inputs
from ml.conversion_model.data_prep.import_prediction_truth import import_truth
from ml.conversion_model.data_prep.team_data import TeamSnapshot
from ml.rec_model.input_contract import team_users
from ml.retraining.replay_handoff import _TIMES
from ml.retraining.steps import utc, delta_versions, validate_quality_audit
from reco.prediction_labels import classify

START = "2019-11-01T00:00:00Z"
BEHAVIOR = "source replay_run_id event_id session_id user_id product_id event_type event_time_utc source_file source_row raw_session_id category_id category_code brand price sequence judge_result behavior_partition behavior_offset"
FEEDBACK = "source replay_run_id log_type prediction_id session_id user_id event_id input_event_id"


def line(row):
    return json.dumps(row, default=stamp, allow_nan=False, sort_keys=True) + "\n"


def pinned(plan, name):
    ref = plan["tables"][name]
    version = plan["delta_versions"][name]
    if (
        type(ref["version"]) is not int
        or ref["version"] != version
        or type(version) is not int
        or version < 0
    ):
        raise ValueError("Pinned version mismatch")
    cols = (BEHAVIOR if name == "silver_behavior" else FEEDBACK).split()
    filters = [("source", "=", "replay"), ("replay_run_id", "=", plan["replay_run_id"])]
    if name == "bronze_feedback":
        filters.append(("log_type", "=", "prediction"))
        if "permille" in plan:
            cols.append("input_time_utc")
    if "parquet" in ref:
        path = Path(ref["parquet"])
        if digest(path) != ref["sha256"]:
            raise ValueError("Source hash mismatch")
        table = pq.read_table(path, columns=cols, filters=filters)
        if digest(path) != ref["sha256"]:
            raise ValueError("Source changed during collection")
        return table
    from deltalake import DeltaTable

    table = DeltaTable(ref["uri"].replace("s3a://", "s3://", 1), version=version)
    if table.version() != version:
        raise ValueError("Unexpected Delta snapshot")
    return table.to_pyarrow_table(columns=cols, filters=filters)


def actions(plan, boundary, root):
    table = pinned(plan, "silver_behavior")
    if "permille" in plan:
        times = table["event_time_utc"]
        if times.null_count:
            raise ValueError("Missing event timestamp")
        if pa.types.is_timestamp(times.type):
            table = table.filter(
                pc.less(times, pa.scalar(utc(MONTH_END), type=times.type))
            )
        else:
            end = utc(MONTH_END)
            table = table.filter(
                pa.array([utc(stamp(t.as_py())) < end for t in times], type=pa.bool_())
            )
    coverage = []
    for part in table["behavior_partition"].unique().to_pylist():
        offsets = table.filter(pc.equal(table["behavior_partition"], part))[
            "behavior_offset"
        ]
        coverage.append(
            dict(
                partition=part,
                rows=len(offsets),
                distinct_offsets=pc.count_distinct(offsets).as_py(),
                minimum=pc.min(offsets).as_py(),
                maximum=pc.max(offsets).as_py(),
            )
        )
    require_coverage(boundary, coverage)
    late = defaultdict(list)
    for row in table.filter(pc.equal(table["judge_result"], "late")).to_pylist():
        late[row["user_id"]].append(
            (row["session_id"], utc(stamp(row["event_time_utc"])))
        )
    passed = table.filter(pc.equal(table["judge_result"], "passed")).sort_by(
        [(k, "ascending") for k in ("event_time_utc", "source_file", "source_row")]
    )
    if (
        not len(passed)
        or not utc(plan["start"])
        <= utc(stamp(passed["event_time_utc"][0].as_py()))
        < utc(plan["start"]) + timedelta(days=1)
        or utc(stamp(passed["event_time_utc"][-1].as_py())) >= utc(MONTH_END)
    ):
        raise ValueError("Missing first day of replay")
    pq.write_table(passed, root / "events.parquet")
    return passed, late


def stream(table):
    for batch in table.to_batches(max_chunksize=8192):
        yield from batch.to_pylist()


def prediction_groups(plan):
    run = plan["replay_run_id"]
    predictions = defaultdict(list)
    for row in stream(pinned(plan, "bronze_feedback")):
        same_run(row, run)
        if "permille" in plan and utc(stamp(row["input_time_utc"])) >= utc(MONTH_END):
            continue
        if (
            not row["prediction_id"]
            or not row["input_event_id"]
            or row["event_id"] != row["input_event_id"]
        ):
            raise ValueError("Unlinked prediction")
        predictions[row["input_event_id"]].append(row)
    return predictions


def outputs(plan, root, table):
    run = plan["replay_run_id"]
    predictions = prediction_groups(plan)
    requests = {}
    if "permille" in plan:
        from data06.retraining_boundary import reconcile_prefix

        path, receipt = reconcile_prefix(plan, table, root)
    else:
        path = Path(plan["responses"])
        receipt = decode(Path(plan["summary"]).read_bytes())
    summary = receipt["reconciliation"]
    if (
        summary["reconciled"] is not True
        or receipt["summary"]["zero_failures"] is not True
    ):
        raise ValueError("Replay generator incomplete")
    count = 0
    seen = set()
    for row in json_rows(path, {"request_id", "event_id", "status", "replay_run_id"}):
        same_run(row, run)
        count += 1
        if row["record_type"] != "replay_recommendation" or row["event_id"] in seen:
            raise ValueError("Duplicate or invalid recommendation")
        seen.add(row["event_id"])
        if (
            row["status"] == "ok"
            and row["is_fallback"] is False
            and row["http_status"] == 200
        ):
            requests[row["event_id"]] = {
                k: row[k]
                for k in "request_id source replay_run_id user_id session_id product_id occurred_at retriever_version".split()
            }
    if (
        count != summary["jsonl_line_count"]
        or len(requests) != summary["personalized_records"]
        or not requests
        or not predictions
    ):
        raise ValueError("Missing replay evidence")
    return requests, predictions


def identity(row):
    return {k: row[k] for k in ("source", "replay_run_id", "user_id", "session_id")}


def request_for(row, reply, position, bought):
    if (
        row["event_type"] != "view"
        or identity(row) != identity(reply)
        or str(reply["product_id"]) != str(row["product_id"])
        or utc(reply["occurred_at"]) != utc(stamp(row["event_time_utc"]))
    ):
        raise ValueError("Request and event disagree")
    # Offline reconstruction anchored to this view, never claim a later Redis prefix.
    return dict(
        identity(row),
        event_id=row["event_id"],
        request_id=reply["request_id"],
        retriever_version=reply["retriever_version"],
        read_at_utc=stamp(row["event_time_utc"]),
        visible_event_count=position,
        browser_purchase_ids=sorted(bought),
        excluded_ids=sorted(bought),
        reconstruction="ordered_view_prefix",
    )


def observe(row, logs, recent):
    action = {k: row[k] for k in ("event_type", "product_id", "sequence", "event_id")}
    action.update(
        event_time_utc=stamp(row["event_time_utc"]), product_id=str(row["product_id"])
    )
    if row["event_type"] in ("view", "cart"):
        recent.append(action)
    for log in logs:
        if identity(row) != identity(log) or action["event_type"] not in (
            "view",
            "cart",
        ):
            raise ValueError("Prediction does not match the observed session")
        sequence_inputs(
            list(recent),
            event_time=action["event_time_utc"],
            sequence=action["sequence"],
            event_id=action["event_id"],
        )
        yield dict(
            identity(row),
            **action,
            prediction_id=log["prediction_id"],
            actions=list(recent),
        )


def collect_events(plan, root, table, late):
    requests, predictions = outputs(plan, root, table)
    sessions, observed = {}, []
    recent = defaultdict(lambda: deque(maxlen=5))
    purchases = defaultdict(set)
    with (root / "requests.jsonl").open("x", encoding="utf8") as sink:
        for pos, row in enumerate(stream(table), 1):
            key = row["session_id"]
            when = utc(stamp(row["event_time_utc"]))
            session = sessions.setdefault(
                key, dict(identity(row), started_at_utc=when, buys=[])
            )
            if (
                not key
                or not row["raw_session_id"]
                or session["user_id"] != row["user_id"]
            ):
                raise ValueError("Missing or reused session")
            session["last_event_at_utc"] = when
            if row["event_type"] == "purchase":
                session["buys"].append(when)
                purchases[row["raw_session_id"]].add(int(row["product_id"]))
            reply = requests.pop(row["event_id"], None)
            if reply:
                sink.write(
                    line(
                        request_for(
                            row, reply, pos, purchases.get(row["raw_session_id"], set())
                        )
                    )
                )
            logs = predictions.pop(row["event_id"], [])
            observed.extend(observe(row, logs, recent[key]))
    del recent, purchases
    if requests or predictions:
        raise ValueError("Unmatched replay logs")
    for key, visit in sessions.items():
        end = visit["last_event_at_utc"] + timedelta(minutes=30)
        flagged = any(
            s == key or (not s and visit["started_at_utc"] <= at <= end)
            for s, at in late[visit["user_id"]]
        )
        final = end + timedelta(seconds=1)
        ready = not flagged and final < utc(MONTH_END)
        visit.update(
            has_late=flagged,
            confirmed_at_utc=final if ready else None,
            label_status="confirmed" if ready else "open_at_end",
        )
    pq.write_table(
        pa.Table.from_pylist(
            [{k: v for k, v in r.items() if k != "buys"} for r in sessions.values()]
        ),
        root / "sessions.parquet",
    )
    return sessions, observed


def labeled(row, session, context):
    cutoff, snapshot = context
    at = utc(row["event_time_utc"])
    final = session["confirmed_at_utc"]
    closed = bool(final and final < cutoff)
    visit = dict(
        user_id=row["user_id"],
        started_at=session["started_at_utc"],
        watermark=cutoff,
        complete_before_utc=cutoff,
        is_closed=closed,
        closed_at=final,
        has_late_events=session["has_late"],
    )
    buys = [
        SimpleNamespace(ts=t.timestamp(), action=2)
        for t in session["buys"]
        if t < cutoff
    ]
    y, status, reason, _ = classify(row, at, visit, buys)
    key = dict(
        identity(row),
        prediction_id=row["prediction_id"],
        fixture_only=False,
        snapshot_id=snapshot,
    )
    label = dict(
        key,
        status=status,
        label=y,
        reason=reason,
        visit_closed_at=final if status == "final" else None,
    )
    return label, dict(key, confirmed_at_utc=final) if status == "final" else None


def materialize(folder, meta, sessions, observed):
    cutoff = utc(meta["complete_before_utc"])
    snap = folder / "snapshot"
    snap.mkdir(parents=True)
    (snap / "snapshot.json").write_text(line(meta), encoding="utf8")
    labels = []
    written = set()
    with (
        (snap / "observations.jsonl").open("x", encoding="utf8") as obs,
        (snap / "visits.jsonl").open("x", encoding="utf8") as visits,
        (folder / "confirmations.jsonl").open("x", encoding="utf8") as confirmations,
    ):
        for row in observed:
            if utc(row["event_time_utc"]) >= cutoff:
                continue
            s = sessions[row["session_id"]]
            label, confirmed = labeled(row, s, (cutoff, meta["snapshot_id"]))
            labels.append(label)
            obs.write(line(row))
            if confirmed:
                confirmations.write(line(confirmed))
            if row["session_id"] not in written:
                written.add(row["session_id"])
                end = s["confirmed_at_utc"]
                closed = bool(end and end < cutoff)
                visits.write(
                    line(
                        dict(
                            identity(row),
                            started_at_utc=s["started_at_utc"],
                            ended_at_utc=end - timedelta(seconds=1) if closed else None,
                            late_event=s["has_late"],
                            first_purchase_at_utc=s["buys"][0]
                            if closed and s["buys"]
                            else None,
                        )
                    )
                )
    if not labels or not any(r["status"] == "final" for r in labels):
        raise ValueError("No confirmed predictions at cutoff")
    path = folder / "team_labels.parquet"
    pq.write_table(pa.Table.from_pylist(labels), path)
    import_truth(
        path,
        meta["replay_run_id"],
        snap / "truth.jsonl",
        folder / "confirmations.jsonl",
        visit_close_basis="first_closed_second",
        expected_snapshot_id=meta["snapshot_id"],
    )
    loaded = TeamSnapshot.load(snap)
    if len(loaded.truth) != len(labels) or set(loaded.truth) != set(
        loaded.observations
    ):
        raise ValueError("ML snapshot reconciliation failed")


def snapshot(plan, root, cutoff, evidence, fetch):
    sample, sessions, observed = evidence
    ref = plan["audits"][cutoff]
    raw = fetch(ref["uri"])
    if "sha256" in ref:
        import hashlib

        if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
            raise ValueError("Audit changed after planning")
    audit = decode(raw)
    validate_quality_audit(audit, ref["run_id"], ref["snapshot_id"])
    if (
        delta_versions(audit) != plan["delta_versions"]
        or audit["attempt"] != ref["attempt"]
    ):
        raise ValueError("Audit and replay source pins differ")
    run = plan["replay_run_id"]
    meta = dict(
        source="replay",
        replay_run_id=run,
        complete_before_utc=cutoff,
        observation_start_utc=plan["start"],
        sample=sample,
        snapshot_id=ref["snapshot_id"],
        delta_versions=plan["delta_versions"],
        input_version="sequence-input-v1",
        label_version="purchase-label-v3",
    )
    monthly = cutoff == MONTH_END
    folder = root / ("evaluation" if monthly else cutoff[11:13] + "/purchase")
    materialize(folder, meta, sessions, observed)
    if monthly:
        (folder / "quality-audit.json").write_bytes(raw)
    else:
        (folder / "audit_uri.txt").write_text(ref["uri"], encoding="utf8")


def collect_into(root, plan, fetch):
    completed = completion_document(plan["completion"])
    run = plan["replay_run_id"]
    if (
        completed["replay_run_id"] != run
        or utc(completed["complete_before_utc"]) != utc(MONTH_END)
        or plan["start"] != (SHORT_START if "training_source" in plan else START)
        or "silver_behavior" not in completed["delta_versions"]
        or completed.get("fixture_only", False) is not False
        or any(
            plan["delta_versions"].get(k) != v
            for k, v in completed["delta_versions"].items()
        )
    ):
        raise ValueError("Wrong replay, boundary or source versions")
    manifest = Path(plan["sample"]).resolve()
    (tier,) = [
        t for t in decode(manifest.read_bytes())["tiers"] if t["basis_points"] == 200
    ]
    users = child(manifest.parent, tier["users_file"])
    target = root / "sample"
    target.mkdir()
    shutil.copyfile(manifest, target / "manifest.json")
    shutil.copyfile(users, child(target, tier["users_file"]))
    _, sample, _ = team_users(target / "manifest.json")
    batch = decode(Path(plan["interest_batches"]).read_bytes())
    same_run(batch, run)
    (root / "interest_batches.json").write_text(line(batch), encoding="utf8")
    table, late = actions(plan, completed["source_end_offsets"], root)
    sessions, observed = collect_events(plan, root, table, late)
    del table
    cutoffs = (*_TIMES, MONTH_END)
    if "training_source" in plan:
        from data06.split_retraining import stage_training

        if plan["training_replay_run_id"] != TRAINING_RUN or run == TRAINING_RUN:
            raise ValueError("Invalid replay pair")
        stage_training(plan, root)
        cutoffs = (MONTH_END,)
    for cutoff in cutoffs:
        snapshot(plan, root, cutoff, (sample, sessions, observed), fetch)


def counts(root):
    result = {}
    for t in _TIMES:
        path = root / (t[11:13] + "-requests.review.jsonl")
        bucket = dict(
            training=0, validation=0, evaluation=0, evaluation_with_purchase=0
        )
        for row in json_rows(path, {"split", "eligible_purchase_ids"}):
            bucket[row["split"]] += 1
            if row["split"] == "evaluation" and row["eligible_purchase_ids"]:
                bucket["evaluation_with_purchase"] += 1
        if (root / "training").is_dir():
            training = root / "training" / path.name
            for row in json_rows(training, {"split"}):
                bucket[row["split"]] += 1
        if not all(bucket[key] for key in ("training", "validation", "evaluation")):
            raise ValueError("Missing training, validation or evaluation requests")
        result[t] = bucket
    return result


def install(stage, target):
    if not target.exists():
        stage.rename(target)
        return
    for path in stage.rglob("*"):
        if path.is_file() and digest(path) != digest(
            child(target, path.relative_to(stage).as_posix())
        ):
            raise FileExistsError("Conflicting collected inputs")


def collect(config, source, run, fetch=read_audit):
    from data06.prepare_retraining import freeze

    plan = decode(Path(config).read_bytes())
    same_run(plan, identifier(run))
    if plan.get("request_mode") != "ordered_view_prefix":
        raise ValueError("Explicit offline recommendation reconstruction mode required")
    if run.startswith("FORMAT_ONLY_") and fetch is read_audit:
        raise ValueError("No fixture collection")
    parent = Path(source).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    target = child(parent, run)
    with TemporaryDirectory(dir=parent) as tmp:
        folder = Path(tmp).resolve()
        stage = folder / "input"
        stage.mkdir()
        collect_into(stage, plan, fetch)
        check = folder / "check"
        check.mkdir()
        freeze(stage, check, run, fetch)
        report = dict(
            replay_run_id=run,
            request_mode=plan["request_mode"],
            delta_versions=plan["delta_versions"],
            requests=counts(check),
        )
        (stage / "collection.json").write_text(line(report), encoding="utf8")
        install(stage, target)
    return target
