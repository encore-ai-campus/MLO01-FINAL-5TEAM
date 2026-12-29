"""Assemble pinned replay exports for ML. Never start a training run."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from reco.replay_resume import unique_object


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_object)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9_-]+", value):
        raise ValueError("Invalid run ID")
    return value


def child(root, name):
    path = root / name
    if not name or Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name:
        raise ValueError("Unsafe export path")
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("Redirected export")
    return path


def json_rows(path, required):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            row = decode(line)
            if not required <= row.keys():
                raise ValueError(f"Missing fields in {path.name}")
            yield row


def rows(path, required):
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq

        with pq.ParquetFile(path) as source:
            if not required <= set(source.schema_arrow.names):
                raise ValueError(f"Missing fields in {path.name}")
            for batch in source.iter_batches(columns=sorted(required), batch_size=8192):
                yield from batch.to_pylist()
    else:
        yield from json_rows(path, required)


def check_scope(path, replay, fields, snapshot=None):
    required = set(fields.split()) | {"replay_run_id"}
    if snapshot:
        required.update(("snapshot_id", "fixture_only"))
    count = 0
    for row in rows(path, required):
        if row["replay_run_id"] != replay or row.get("source", "replay") != "replay":
            raise ValueError(f"Different replay in {path.name}")
        if snapshot and (
            row["snapshot_id"] != snapshot or row["fixture_only"] is not False
        ):
            raise ValueError(f"Different snapshot or fixture in {path.name}")
        count += 1
    if not count:
        raise ValueError(f"Empty export: {path.name}")
    return count


def read_audit(uri):
    import boto3

    url = urlsplit(uri)
    if (
        url.scheme != "s3"
        or not url.netloc
        or not url.path
        or url.query
        or url.fragment
    ):
        raise ValueError("Expected an immutable S3 audit key")
    client = boto3.client("s3", endpoint_url=os.getenv("AWS_ENDPOINT_URL_S3"))
    return client.get_object(Bucket=url.netloc, Key=url.path.lstrip("/"))["Body"].read()


def check_audit(meta, audit, run, attempt):
    from ml.retraining.steps import delta_versions, validate_quality_audit

    validate_quality_audit(audit, run, meta["snapshot_id"])
    if (
        type(attempt) is not int
        or attempt < 1
        or type(audit["attempt"]) is not int
        or audit["attempt"] != attempt
    ):
        raise ValueError("Different audit attempt")
    if delta_versions(audit) != delta_versions(meta):
        raise ValueError("Different audited versions")


class Export:
    def __init__(self, root, source, spec):
        self.root, self.source, self.spec = root, source, spec
        self.replay = identifier(spec["replay_run_id"])
        self.files = {}

    def copy(self, name):
        ref = self.spec["files"][name]
        src = child(self.source, ref["path"])
        dst = child(self.root, name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as reader, dst.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        checksum = digest(dst)
        if checksum != ref["sha256"]:
            raise ValueError(f"Changed input: {name}")
        self.files[name] = checksum
        return dst

    def sample(self):
        from ml.rec_model.input_contract import team_users

        manifest = self.copy("sample/manifest.json")
        (tier,) = [
            row
            for row in decode(manifest.read_bytes())["tiers"]
            if row["basis_points"] == 200
        ]
        child(manifest.parent, tier["users_file"])
        self.copy("sample/" + tier["users_file"])
        return team_users(manifest)[1]

    def purchase(self, folder, sample):
        from ml.conversion_model.workflows.train_october import SNAPSHOT_FILES

        snapshot = folder + "/snapshot/"
        meta = decode(self.copy(snapshot + "snapshot.json").read_bytes())
        if (
            meta["source"] != "replay"
            or meta["replay_run_id"] != self.replay
            or not meta["snapshot_id"]
        ):
            raise ValueError("Purchase snapshot belongs to another replay")
        if any(
            meta["sample"][k] != sample[k]
            for k in ("version", "basis_points", "user_list_sha256")
        ):
            raise ValueError("Different shared sample")
        for filename in SNAPSHOT_FILES:
            if filename != "snapshot.json":
                check_scope(
                    self.copy(snapshot + filename), self.replay, "source user_id"
                )
        for filename in ("team_labels.parquet", "confirmations.jsonl"):
            fields = "source prediction_id user_id "
            fields += (
                "status label reason visit_closed_at"
                if filename.endswith("parquet")
                else "confirmed_at_utc"
            )
            check_scope(
                self.copy(folder + "/" + filename),
                self.replay,
                fields,
                meta["snapshot_id"],
            )
        return meta

    def recommendation(self, hour):
        prefix = f"{hour}/recommendation/{hour}-"
        events = self.copy(prefix + "events.parquet")
        requests = self.copy(prefix + "requests.review.jsonl")
        check_scope(
            events,
            self.replay,
            "event_id event_time_utc source_file source_row session_id "
            "raw_session_id user_id product_id event_type price",
        )
        check_scope(
            requests,
            self.replay,
            "request_id event_id user_id session_id split visible_event_count "
            "read_at_utc truth_final_at_utc eligible_purchase_ids last_raw_session_event_utc "
            "browser_purchase_ids retriever_version",
        )

    def training(self, cutoff, sample, monthly, fetch):
        from ml.retraining.replay_catalog import _schedule
        from ml.retraining.scheduled_replay import windows
        from ml.retraining.steps import delta_versions, utc

        hour = cutoff[11:13]
        row = self.spec["cutoffs"][cutoff]
        meta = self.purchase(hour + "/purchase", sample)
        if (
            monthly["snapshot_id"] == meta["snapshot_id"]
            or delta_versions(monthly) != delta_versions(meta)
            or utc(monthly["complete_before_utc"])
            < utc(windows(cutoff)["conversion_model"][1])
        ):
            raise ValueError("Evaluation does not cover this cutoff")
        run = identifier(row["run_id"])
        times = [utc(item["cutoff_utc"]) for item in row["interest_batches"]]
        if times != sorted(times):
            raise ValueError("Interest batches must be in cutoff order")
        raw = fetch(row["audit_uri"])
        if run == self.replay or hashlib.sha256(raw).hexdigest() != row["audit_sha256"]:
            raise ValueError("Invalid training audit reference")
        check_audit(meta, decode(raw), run, row["audit_attempt"])
        _schedule(meta, cutoff, row)
        self.recommendation(hour)
        return {k: row[k] for k in ("run_id", "audit_attempt", "interest_batches")}

    def build(self, until, fetch):
        from ml.retraining.replay_handoff import _TIMES
        from ml.retraining.replay_materials import ReplayMaterials

        sample = self.sample()
        monthly = self.purchase("evaluation", sample)
        audit = decode(self.copy("evaluation/quality-audit.json").read_bytes())
        check_audit(monthly, audit, self.replay, audit["attempt"])
        cuts = {
            t: self.training(t, sample, monthly, fetch)
            for t in _TIMES[: _TIMES.index(until) + 1]
        }
        if len({x["run_id"] for x in cuts.values()}) != len(cuts):
            raise ValueError("Duplicate audit run")
        ReplayMaterials(
            self.root, self.files, {"replay_run_id": self.replay}
        ).verify_files()
        return dict(replay_run_id=self.replay, verified_hashes=self.files, cutoffs=cuts)


def install_files(stage, target, files, committed):
    for name, sha in files.items():
        path = child(target, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not committed and not path.exists():
            os.link(stage / name, path)
        if digest(path) != sha:
            raise ValueError(f"Conflicting export: {name}")


def publish(source, destination, replay, until, fetch=read_audit):
    root = Path(source).resolve()
    spec = decode(child(root, "sources.json").read_bytes())
    if spec["replay_run_id"] != identifier(replay):
        raise ValueError("Different requested replay")
    if replay.startswith("FORMAT_ONLY_") and fetch is read_audit:
        raise ValueError("Do not publish layout fixtures")
    parent = Path(destination).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    target = child(parent, replay)
    with TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp).resolve()
        inventory = Export(stage, root, spec).build(until, fetch)
        data = (
            json.dumps(inventory, sort_keys=True, allow_nan=False, indent=2) + "\n"
        ).encode()
        marker = (hashlib.sha256(data).hexdigest() + "\n").encode()
        target.mkdir(exist_ok=True)
        ready = child(target, "data.json.sha256")
        committed = ready.exists()
        if committed and ready.read_bytes() != marker:
            raise FileExistsError("Already committed a different inventory")
        install_files(stage, target, inventory["verified_hashes"], committed)
        for name, payload in (("data.json", data), ("data.json.sha256", marker)):
            path = child(target, name)
            if not committed and not path.exists():
                (stage / name).write_bytes(payload)
                os.link(stage / name, path)
            if path.read_bytes() != payload:
                raise ValueError(f"Conflicting export: {name}")
        return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("source", "destination", "replay", "until"):
        parser.add_argument("--" + key, required=True)
    print(publish(**vars(parser.parse_args())))
