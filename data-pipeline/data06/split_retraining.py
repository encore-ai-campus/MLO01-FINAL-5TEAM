"""Pin a reviewed training replay independently of a shorter evaluation run."""

import hashlib
import json
import shutil
from pathlib import Path

from ml.rec_model.input_contract import team_users
from ml.retraining.replay_handoff import _TIMES
from ml.retraining.steps import utc
from data06.export_retraining import (
    check_audit,
    check_splits,
    child,
    decode,
    digest,
    identifier,
)
from data06.prepare_retraining import (
    MONTH_END,
    SHORT_START,
    TRAINING_RUN,
    cutoff_inputs,
    same_run,
    split_requests,
    upstream_files,
)


def audit_requests(env, run):
    source = Path(env["TRAINING_SOURCE"]).resolve()
    if source.name != TRAINING_RUN or run == TRAINING_RUN:
        raise ValueError("Invalid training source")
    refs = {}
    identifier(run)
    for cutoff in _TIMES:
        hour = cutoff[11:13]
        meta = decode(
            child(source, hour + "/purchase/snapshot/snapshot.json").read_bytes()
        )
        same_run(meta, TRAINING_RUN)
        if utc(meta["complete_before_utc"]) != utc(cutoff):
            raise ValueError("Training cutoff differs")
        train = identifier(
            env.get("TRAIN_RUN_TEMPLATE", "{run}-{hour}").format(
                run=run, hour=utc(cutoff).strftime("%Y%m%d%H")
            )
        )
        if train in (run, TRAINING_RUN) or any(
            x["run_id"] == train for x in refs.values()
        ):
            raise ValueError("Reused training ID")
        attempt = int(env.get("TRAIN_AUDIT_ATTEMPT_" + hour, "1"))
        snapshot = identifier(meta["snapshot_id"])
        uri = (
            f"s3://{env['ML_QUALITY_BUCKET']}/quality/{train}/{snapshot}/{attempt}.json"
        )
        if attempt <= 0 or snapshot in {item["snapshot_id"] for item in refs.values()}:
            raise ValueError("Invalid audit attempt or repeated snapshot")
        refs[cutoff] = dict(
            uri=uri,
            run_id=train,
            snapshot_id=snapshot,
            audit_attempt=attempt,
            delta_versions=meta["delta_versions"],
            replay_run_id=TRAINING_RUN,
            cutoff_utc=cutoff,
        )
    return refs


def plan_training(env, run, fetch):
    source = Path(env["TRAINING_SOURCE"]).resolve()
    refs = {}
    for cutoff, meta in audit_requests(env, run).items():
        train, uri, attempt = meta["run_id"], meta["uri"], meta["audit_attempt"]
        raw = fetch(uri)
        audit = decode(raw)
        check_audit(meta, audit, train, attempt)
        if audit.get("replay_run_id", TRAINING_RUN) != TRAINING_RUN or utc(
            audit.get("cutoff_utc", cutoff)
        ) != utc(cutoff):
            raise ValueError("Foreign training audit")
        refs[cutoff] = dict(
            uri=uri, run_id=train, sha256=hashlib.sha256(raw).hexdigest()
        )
    pins = {name: digest(child(source, name)) for name in training_files(source)}
    return dict(
        training_source=str(source),
        training_replay_run_id=TRAINING_RUN,
        training_sha256=pins,
        training_audits=refs,
        start=SHORT_START,
    )


def training_files(source):
    for name in upstream_files(source):
        if not name.startswith("evaluation/"):
            yield name
    yield from ("interest_batches.json", "reviewed.jsonl", "events.parquet")


def stage_training(plan, root):
    source = Path(plan["training_source"]).resolve()
    if source.name != TRAINING_RUN:
        raise ValueError("Foreign training folder")
    folder = root / "training"
    for name in training_files(source):
        target = child(folder, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(child(source, name), target)
        if digest(target) != plan["training_sha256"][name]:
            raise ValueError("Training input changed")
    for t in _TIMES:
        folder.joinpath(t[11:13], "purchase/audit_uri.txt").write_text(
            plan["training_audits"][t]["uri"], encoding="utf8"
        )
    (folder / "audit_refs.json").write_text(
        json.dumps(plan["training_audits"]), encoding="utf8"
    )


def training_prefix(events, cutoff, target):
    """History.observe already checked ordering. Removing a suffix preserves positions."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    with (
        pq.ParquetFile(events) as source,
        pq.ParquetWriter(target, source.schema_arrow, compression="zstd") as writer,
    ):
        end = utc(cutoff)
        for batch in source.iter_batches():
            times = batch.column("event_time_utc")
            if pa.types.is_timestamp(times.type):
                mask = pc.less(times, pa.scalar(end, type=times.type))
            else:
                mask = pa.array([utc(t) < end for t in times.to_pylist()])
            writer.write_batch(batch.filter(mask))
            if pc.any(pc.invert(mask)).as_py():
                break
    return target


def pair_paths(source, run):
    old = child(source, "training")
    if run == TRAINING_RUN:
        raise ValueError("Identical training and evaluation replay")
    sample = team_users(child(source, "sample/manifest.json"))[1]
    if sample != team_users(child(old, "sample/manifest.json"))[1]:
        raise ValueError("Different shared sample")
    inputs = list(upstream_files(source))

    def location(name):
        return child(
            source if name.startswith(("evaluation/", "sample/")) else old, name
        )

    paths = {name: location(name) for name in inputs}
    paths.update(
        {
            k: child(source, k)
            for k in (
                "events.parquet",
                "interest_batches.json",
                "requests.jsonl",
                "sessions.parquet",
            )
        }
    )
    extra = [
        "events.parquet",
        "interest_batches.json",
        "reviewed.jsonl",
        "audit_refs.json",
    ]
    extra.extend(t[11:13] + "/purchase/audit_uri.txt" for t in _TIMES)
    paths.update({"training/" + k: child(old, k) for k in extra})
    before = {k: digest(v) for k, v in paths.items()}
    return old, inputs, paths, before


def pair_schedules(paths, old, run, fetch):
    monthly = decode(paths["evaluation/snapshot/snapshot.json"].read_bytes())
    same_run(monthly, run)
    if utc(monthly["complete_before_utc"]) != utc(MONTH_END) or utc(
        monthly["observation_start_utc"]
    ) != utc(SHORT_START):
        raise ValueError("Wrong evaluation coverage")
    cuts, schedules = cutoff_inputs(old, TRAINING_RUN, fetch)
    refs = decode(paths["training/audit_refs.json"].read_bytes())
    batch = decode(paths["interest_batches.json"].read_bytes())
    same_run(batch, run)
    for t, row in cuts.items():
        if (row["audit_sha256"], row["audit_uri"], row["run_id"]) != (
            refs[t]["sha256"],
            refs[t]["uri"],
            refs[t]["run_id"],
        ):
            raise ValueError("Training audit changed")
        row["evaluation_interest_batches"] = batch["batches"]
    return cuts, schedules


def recommendation_files(source, stage, run, schedules, before):
    old = child(source, "training")
    files = {}
    for role, owner, src, directory, label in (
        ("training", TRAINING_RUN, old, stage / "training", ""),
        ("evaluation", run, source, stage, "evaluation-"),
    ):
        directory.mkdir(exist_ok=True)
        results = split_requests(src, directory, owner, schedules, role)
        events = directory / "events.parquet"
        shutil.copyfile(child(src, "events.parquet"), events)
        key = "training/events.parquet" if label == "" else "events.parquet"
        if digest(events) != before[key]:
            raise ValueError("Events changed while copying")
        for t, path in results.items():
            check_splits(path, schedules[t], t, role=role)
            h = t[11:13]
            prefix = f"{h}/recommendation/{h}-{label}"
            selected = events
            if role == "training":
                selected = training_prefix(
                    events, t, directory / (h + "-events.parquet")
                )
            files[prefix + "events.parquet"] = dict(
                path=selected.relative_to(stage).as_posix(), sha256=digest(selected)
            )
            files[prefix + "requests.review.jsonl"] = dict(
                path=path.relative_to(stage).as_posix(), sha256=digest(path)
            )
    return files


def freeze_pair(source, stage, run, fetch):
    old, inputs, paths, before = pair_paths(source, run)
    cuts, schedules = pair_schedules(paths, old, run, fetch)
    files = {}
    for name in inputs:
        target = child(stage, name)
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(paths[name], target)
        files[name] = dict(path=name, sha256=before[name])
    files.update(recommendation_files(source, stage, run, schedules, before))
    if any(digest(path) != before[k] for k, path in paths.items()):
        raise ValueError("Inputs changed during preparation")
    spec = dict(
        replay_run_id=run,
        training_replay_run_id=TRAINING_RUN,
        files=files,
        cutoffs=cuts,
        upstream_sha256=before,
    )
    (stage / "sources.json").write_text(
        json.dumps(spec, sort_keys=True, indent=2), encoding="utf8"
    )
