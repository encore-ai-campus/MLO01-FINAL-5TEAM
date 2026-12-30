"""Offline layout check only. No live publisher or training job."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

from data06.export_retraining import decode, digest, publish
from ml.retraining.replay_catalog import _append
from ml.retraining.replay_handoff import _TIMES
from ml.retraining.replay_materials import ReplayMaterials


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True) + "\n").encode()


def check_retry(export, target, cuts):
    marker = target / "data.json.sha256"
    real_link = os.link

    def interrupt(src, dst):
        if dst.name == marker.name:
            raise InterruptedError("interrupted before commit")
        real_link(src, dst)

    with patch("os.link", side_effect=interrupt):
        try:
            export("good")
        except InterruptedError:
            assert (target / "data.json").exists() and not marker.exists()
        else:
            raise AssertionError("failure not injected")
    export("good")
    original = marker.read_bytes()
    row = cuts[_TIMES[0]]
    checks = []
    for field, bad in (
        ("audit_attempt", 2),
        ("audit_sha256", "0" * 64),
        ("interest_batches", []),
    ):
        with patch.dict(row, {field: bad}):
            try:
                export("good")
            except ValueError as exc:
                checks.append(str(exc))
            else:
                raise AssertionError(field)
        assert marker.read_bytes() == original
    return checks


def check_mixed(paths, add, export, base, event):
    source, destination, run, files = paths
    rejected = []
    for name in (
        "00/purchase/snapshot/snapshot.json",
        "06/recommendation/06-events.parquet",
        "12/recommendation/12-requests.review.jsonl",
        "sample/users.txt",
    ):
        path = source / name
        original = path.read_bytes()
        if name.endswith(".parquet"):
            add(name, [dict(base, **event, replay_run_id="other")])
        elif name.endswith(".txt"):
            path.write_bytes(b"changed")
        else:
            add(name, original.replace(run.encode(), b"other"))
        try:
            export("bad")
        except ValueError as exc:
            assert "replay" in str(exc).lower() or "Changed input" in str(exc), str(exc)
            rejected.append(str(exc))
        else:
            raise AssertionError(name)
        assert not (destination / "bad" / run / "data.json.sha256").exists()
        path.write_bytes(original)
        files[name]["sha256"] = digest(path)
    return rejected


def write_example(target, source, report):
    import shutil

    shutil.copytree(target, report, dirs_exist_ok=True)
    (report.parent / "sources.example.json").write_bytes(
        (source / "sources.json").read_bytes()
    )


def make_sample(run, add, audits, cuts, records):
    events, requests = records
    users = b"123456789\n"
    sample = dict(basis_points=200, user_list_sha256=sha(users), users=1)
    add("sample/users.txt", users)
    add(
        "sample/manifest.json",
        dict(version="test", tiers=[dict(sample, users_file="users.txt")]),
    )
    base = dict(replay_run_id=run, source="replay", user_id="123456789")
    for cutoff in (*_TIMES, "2019-12-01T00:00:00Z"):
        hour = cutoff[11:13]
        monthly = cutoff.startswith("2019-12")
        folder = "evaluation" if monthly else hour + "/purchase"
        snapshot = "demo-" + folder.split("/")[0]
        meta = dict(
            input_version="sequence-input-v1",
            label_version="purchase-label-v3",
            source="replay",
            replay_run_id=run,
            snapshot_id=snapshot,
            delta_versions={"silver_behavior": 0},
            sample=dict(sample, version="test"),
            observation_start_utc="2019-11-01T00:00:00Z",
            complete_before_utc=cutoff,
        )
        add(folder + "/snapshot/snapshot.json", meta)
        for key in ("observations", "truth", "visits"):
            add(folder + "/snapshot/" + key + ".jsonl", base)
        label = dict(
            base,
            prediction_id="test",
            session_id="s",
            snapshot_id=snapshot,
            fixture_only=False,
        )
        add(
            folder + "/team_labels.parquet",
            [
                dict(
                    label,
                    status="confirmed",
                    reason="example",
                    label=0,
                    visit_closed_at=cutoff,
                )
            ],
        )
        add(folder + "/confirmations.jsonl", dict(label, confirmed_at_utc=cutoff))
        audit = dict(
            run_id=run if monthly else "training" + hour,
            snapshot_id=snapshot,
            attempt=1,
            delta_versions=meta["delta_versions"],
            status="pass",
            downstream_allowed=True,
            evaluated_checks=1,
            passed_checks=1,
            failed_checks=0,
        )
        if monthly:
            add(folder + "/quality-audit.json", audit)
            continue
        uri = "s3://example/" + hour + ".json"
        audits[uri] = encode(audit)
        cuts[cutoff] = dict(
            run_id=audit["run_id"],
            audit_uri=uri,
            audit_sha256=sha(audits[uri]),
            audit_attempt=1,
            interest_batches=[
                dict(
                    cutoff_utc="2019-11-01T00:00:00Z",
                    available_at_utc="2019-11-01T00:01:00Z",
                )
            ],
        )
        prefix = hour + "/recommendation/" + hour + "-"
        add(prefix + "events.parquet", [dict(base, **event) for event in events])
        add(
            prefix + "requests.review.jsonl",
            b"".join(encode(dict(base, **r)) for r in requests),
        )

    return base


def verify(root, events, requests, report):
    run = "FORMAT_ONLY_329"
    source = root / "inputs"
    destination = root / "exports"
    files, audits, cuts = {}, {}, {}

    def add(name, data):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".parquet"):
            pq.write_table(pa.Table.from_pylist(data), path)
        else:
            path.write_bytes(data if isinstance(data, bytes) else encode(data))
        files[name] = dict(path=name, sha256=digest(path))

    base = make_sample(run, add, audits, cuts, (events, requests))

    def export(where):
        (source / "sources.json").write_bytes(
            encode(dict(replay_run_id=run, files=files, cutoffs=cuts))
        )
        return publish(source, destination / where, run, _TIMES[-1], audits.__getitem__)

    target = destination / "good" / run
    checks = check_retry(export, target, cuts)
    assert export("good") == target
    data = (target / "data.json").read_bytes()
    marker = (target / "data.json.sha256").read_bytes()
    assert marker == (sha(data) + "\n").encode()
    reader = ReplayMaterials(target, {}, {"replay_run_id": run})
    _append(
        reader, decode(data), dict(replay_run_id=run, verified_hashes={}, cutoffs={})
    )
    for stem in ("00/purchase", "06/purchase", "12/purchase", "evaluation"):
        reader._purchase_files(stem, run)
    rejected = check_mixed(
        (source, destination, run, files), add, export, base, events[0]
    )
    export("good")
    if report:
        write_example(target, source, report)
    return dict(
        files=len(reader.files),
        marker=sha(data),
        rejected=rejected + checks,
        retry=True,
    )


def run_check(events, requests, report=None):
    with (
        TemporaryDirectory() as tmp,
        patch.dict(
            os.environ,
            ML_RETRAINING_OUTPUT_ROOT=tmp,
            ML_CONVERSION_RUN_SPEC="",
            ML_RECOMMENDATION_INPUT_MANIFEST="",
        ),
    ):
        return verify(Path(tmp).resolve(), events, requests, report)


if __name__ == "__main__":
    stamp = "2019-11-02T09:00:00Z"
    print(
        run_check(
            [
                dict(
                    event_id="1",
                    event_time_utc=stamp,
                    source_file="demo",
                    source_row=1,
                    session_id="s",
                    raw_session_id="s",
                    product_id=1,
                    event_type="view",
                    price=1.0,
                )
            ],
            [
                dict(
                    request_id="q",
                    event_id="1",
                    session_id="s",
                    split="training",
                    visible_event_count=1,
                    read_at_utc=stamp,
                    truth_final_at_utc=stamp,
                    eligible_purchase_ids=[],
                    last_raw_session_event_utc=stamp,
                    browser_purchase_ids=[],
                    retriever_version="demo",
                )
            ],
        )
    )
