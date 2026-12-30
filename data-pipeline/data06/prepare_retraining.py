"""Freeze a single monthly replay for the ML handoff. No model training."""

import argparse
from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from ml.retraining.recommendation_inputs import identifier as numeric_id, instant
from ml.retraining.replay_catalog import _schedule
from ml.retraining.replay_handoff import _TIMES
from ml.retraining.steps import utc
from reco.core import targets

from data06.export_retraining import (
    check_audit,
    check_splits,
    child,
    decode,
    digest,
    eligible_split,
    identifier,
    json_rows,
    publish,
    read_audit,
    rows,
    split_windows,
)

TRAINING_RUN = "nov-full-20261212"
SHORT_START = "2019-11-26T23:50:00Z"
MONTH_END = "2019-12-01T00:00:00Z"
REQUEST = set(
    "request_id event_id user_id session_id visible_event_count read_at_utc "
    "browser_purchase_ids retriever_version replay_run_id".split()
)


def stamp(value):
    if isinstance(value, datetime):
        value = value.isoformat()
    return utc(value).isoformat().replace("+00:00", "Z")


def same_run(row, run):
    if (
        row["replay_run_id"] != run
        or row.get("source", "replay") != "replay"
        or row.get("fixture_only", False) is not False
    ):
        raise ValueError("Foreign replay, live row or fixture")


def products(values):
    if not isinstance(values, list):
        raise ValueError("Explicit product ID list required")
    result = {numeric_id(v, "product_id") for v in values}
    if len(result) != len(values):
        raise ValueError("Duplicate product ID")
    return result


class History:
    """Index positions, not whole event rows. Positions are one-based visible counts."""

    def __init__(self):
        self.positions = {}
        self.times = [0]
        self.last = {}
        self.purchases = defaultdict(list)
        self.known = {}
        self.previous = None

    def observe(self, row, run):
        same_run(row, run)
        when = instant(row["event_time_utc"])
        key = when, row["source_file"], row["source_row"]
        event, session = row["event_id"], row["session_id"]
        if (
            not event
            or not session
            or event in self.positions
            or (self.previous and key <= self.previous)
        ):
            raise ValueError("Missing, duplicate or unordered behavior")
        self.previous = key
        pos = len(self.times)
        uid = numeric_id(row["user_id"], "user_id")
        pid = numeric_id(row["product_id"], "product_id")
        self.times.append(when)
        self.positions[event] = (pos, uid, session)
        self.last[uid, session] = when
        self.known.setdefault(pid, pos)
        if row["event_type"] == "purchase":
            self.purchases[uid, session].append(
                SimpleNamespace(order=pos, item=pid, action=2)
            )

    def check(self, row):
        pos, uid, session = self.positions[row["event_id"]]
        count = row["visible_event_count"]
        if (
            numeric_id(row["user_id"], "user_id") != uid
            or row["session_id"] != session
            or type(count) is not int
            or not pos <= count < len(self.times)
            or self.times[count] > instant(row["read_at_utc"])
        ):
            raise ValueError("Request identity or visible prefix differs from behavior")
        products(row["browser_purchase_ids"])
        return pos, (uid, session)

    def resolve(self, row, sessions):
        pos, visit = self.check(row)
        last = self.last[visit]
        if sessions is not None:
            final = sessions[visit]
            if final is None:
                return None
            if final[0] != last:
                raise ValueError("Incomplete session history")
            purchases = self.purchases[visit]
            known = {
                e.item
                for e in purchases
                if self.known[e.item] <= row["visible_event_count"]
            }
            allowed, _ = targets(
                purchases,
                SimpleNamespace(order=pos),
                known,
                products(row["excluded_ids"]),
            )
            row = dict(
                row,
                truth_final_at_utc=final[1],
                eligible_purchase_ids=sorted(allowed),
                last_raw_session_event_utc=datetime.fromtimestamp(
                    last, timezone.utc
                ).isoformat(),
            )
        if instant(row["last_raw_session_event_utc"]) != last or not instant(
            row["read_at_utc"]
        ) <= last <= instant(row["truth_final_at_utc"]):
            raise ValueError("Inconsistent truth timing")
        bought = {e.item for e in self.purchases[visit] if e.order > pos}
        if not products(row["eligible_purchase_ids"]) <= bought:
            raise ValueError("Purchase truth missing from subsequent session events")
        return {
            k: row[k]
            for k in sorted(
                REQUEST
                | {
                    "truth_final_at_utc",
                    "eligible_purchase_ids",
                    "last_raw_session_event_utc",
                }
            )
        }


def read_sessions(path, run):
    fields = "source replay_run_id session_id user_id last_event_at_utc confirmed_at_utc label_status has_late"
    result = {}
    for row in rows(path, set(fields.split())):
        same_run(row, run)
        key = numeric_id(row["user_id"], "user_id"), row["session_id"]
        if key in result:
            raise ValueError("Duplicate session")
        result[key] = None
        if row["label_status"] == "confirmed" and row["has_late"] is False:
            result[key] = (
                instant(row["last_event_at_utc"]),
                stamp(row["confirmed_at_utc"]),
            )
    return result


def write_request(item, sinks, bounds):
    for t, sink in sinks.items():
        split = eligible_split(item, bounds[t])
        if split:
            sink.write(json.dumps(dict(item, split=split), allow_nan=False) + "\n")


def read_history(source, run):
    from ml.rec_model.input_contract import team_users

    users = set(team_users(child(source, "sample/manifest.json"))[0])
    history = History()
    events = child(source, "events.parquet")
    fields = "replay_run_id source event_id session_id user_id product_id event_type event_time_utc source_file source_row"
    for row in rows(events, set(fields.split())):
        if str(row["user_id"]) not in users or row["event_type"] not in {
            "view",
            "cart",
            "purchase",
        }:
            raise ValueError("Invalid action or user outside shared sample")
        history.observe(row, run)
    return history


def request_windows(schedules, role):
    bounds = {t: split_windows(s, t) for t, s in schedules.items()}
    if role is None:
        return bounds
    keys = {"training": ("training", "validation"), "evaluation": ("evaluation",)}
    return {
        cutoff: {key: window[key] for key in keys[role]}
        for cutoff, window in bounds.items()
    }


def split_requests(source, stage, run, schedules, role=None):
    history = read_history(source, run)
    raw = child(source, "requests.jsonl")
    sessions = (
        read_sessions(child(source, "sessions.parquet"), run) if raw.exists() else None
    )
    reviewed = child(source, "reviewed.jsonl")
    if raw.exists() == reviewed.exists():
        raise ValueError("Expected exactly one raw or ML-reviewed request stream")
    bounds = request_windows(schedules, role)
    seen = set()
    paths = {t: stage / (t[11:13] + "-requests.review.jsonl") for t in schedules}
    with ExitStack() as stack:
        sinks = {
            t: stack.enter_context(p.open("x", encoding="utf8", newline="\n"))
            for t, p in paths.items()
        }
        for row in json_rows(raw if sessions is not None else reviewed, REQUEST):
            same_run(row, run)
            key = row["request_id"]
            if (
                not isinstance(key, str)
                or not key.strip()
                or key in seen
                or not row["retriever_version"]
            ):
                raise ValueError("Missing request evidence or repeated request")
            seen.add(key)
            if (
                role == "training"
                and sessions is None
                and not any(eligible_split(row, window) for window in bounds.values())
            ):
                continue
            item = history.resolve(row, sessions)
            if item:
                write_request(item, sinks, bounds)
    return paths


def cutoff_inputs(source, run, fetch):
    cuts, schedules = {}, {}
    batches = decode(child(source, "interest_batches.json").read_bytes())
    same_run(batches, run)
    for t in _TIMES:
        hour = t[11:13]
        folder = child(source, hour + "/purchase")
        meta = decode(child(folder, "snapshot/snapshot.json").read_bytes())
        same_run(meta, run)
        uri = child(folder, "audit_uri.txt").read_text(encoding="utf8").strip()
        raw = fetch(uri)
        audit = decode(raw)
        train = identifier(audit["run_id"])
        check_audit(meta, audit, train, audit["attempt"])
        cuts[t] = dict(
            run_id=train,
            audit_uri=uri,
            audit_attempt=audit["attempt"],
            audit_sha256=hashlib.sha256(raw).hexdigest(),
            interest_batches=batches["batches"],
        )
        schedules[t] = _schedule(meta, t, cuts[t])
    return cuts, schedules


def upstream_files(source):
    from ml.conversion_model.workflows.train_october import SNAPSHOT_FILES

    yield "sample/manifest.json"
    tiers = decode(child(source, "sample/manifest.json").read_bytes())["tiers"]
    (tier,) = [v for v in tiers if v["basis_points"] == 200]
    child(child(source, "sample"), tier["users_file"])
    yield "sample/" + tier["users_file"]
    yield "evaluation/quality-audit.json"
    for folder in ("00/purchase", "06/purchase", "12/purchase", "evaluation"):
        for name in SNAPSHOT_FILES:
            yield folder + "/snapshot/" + name
        yield folder + "/team_labels.parquet"
        yield folder + "/confirmations.jsonl"


def freeze(source, stage, run, fetch):
    if child(source, "training").exists():
        from data06.split_retraining import freeze_pair

        return freeze_pair(source, stage, run, fetch)
    inputs = list(upstream_files(source))
    evidence = ["events.parquet", "interest_batches.json", *inputs]
    evidence.extend(t[11:13] + "/purchase/audit_uri.txt" for t in _TIMES)
    evidence.extend(
        ["requests.jsonl", "sessions.parquet"]
        if child(source, "requests.jsonl").exists()
        else ["reviewed.jsonl"]
    )
    before = {name: digest(child(source, name)) for name in evidence}
    cuts, schedules = cutoff_inputs(source, run, fetch)
    monthly = decode(child(source, "evaluation/snapshot/snapshot.json").read_bytes())
    if utc(monthly["complete_before_utc"]) != utc(MONTH_END):
        raise ValueError("Monthly snapshot incomplete")
    paths = split_requests(source, stage, run, schedules)
    files = {}
    for name in [*inputs, "events.parquet"]:
        path = child(stage, name)
        path.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(child(source, name), path)
        files[name] = dict(path=name, sha256=before[name])
    events = files.pop("events.parquet")
    for t, path in paths.items():
        counts = check_splits(path, schedules[t], t)
        if not counts.get("evaluation"):
            raise ValueError("No eligible evaluation requests for " + t)
        prefix = t[11:13] + "/recommendation/" + t[11:13] + "-"
        files[prefix + "events.parquet"] = events
        files[prefix + "requests.review.jsonl"] = dict(
            path=path.name, sha256=digest(path)
        )
    if any(digest(child(source, k)) != v for k, v in before.items()):
        raise ValueError("Upstream changed during preparation")
    spec = dict(replay_run_id=run, files=files, cutoffs=cuts, upstream_sha256=before)
    (stage / "sources.json").write_text(
        json.dumps(spec, sort_keys=True, indent=2), encoding="utf8"
    )


def prepare(source, work, destination, replay, fetch=read_audit):
    run = identifier(replay)
    if run.startswith("FORMAT_ONLY_") and fetch is read_audit:
        raise ValueError("Never export test fixtures")
    source = child(Path(source).resolve(), run)
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    target = child(work, run)
    with TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp).resolve() / "bundle"
        stage.mkdir()
        freeze(source, stage, run, fetch)
        if target.exists():
            if digest(child(target, "sources.json")) != digest(stage / "sources.json"):
                raise FileExistsError("Conflicting prepared replay")
        else:
            # Validate before retaining a frozen bundle. Invalid inputs must be repairable.
            result = publish(stage, destination, run, _TIMES[-1], fetch)
            stage.rename(target)
            return result
    return publish(target, destination, run, _TIMES[-1], fetch)


def require_month_end(client, replay):
    from ml.retraining.scheduled_replay import _closed

    if not _closed(client, identifier(replay), utc(MONTH_END)):
        raise ValueError("Missing December 1 day-close or resume evidence")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--collect-config", help="Pinned replay sources to gather before export"
    )
    mode.add_argument("--auto-plan", help="Shared directory containing daily outputs")
    for key in ("source", "work", "destination", "replay"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args()
    from reco.replay_redis import clock_client

    with clock_client(os.environ["REPLAY_REDIS_CLOCK_URL"]) as client:
        require_month_end(client, args.replay)
    config = vars(args).pop("collect_config")
    auto = vars(args).pop("auto_plan")
    if auto:
        from data06.retraining_boundary import build_plan

        config = build_plan(auto, args.replay, os.environ)
    if config:
        from data06.collect_retraining import collect

        collect(config, args.source, args.replay)
    print(prepare(**vars(args)))
