"""Pin the archived development replay separately from the active evaluation replay."""
from datetime import timedelta
import re

from ml.retraining.replay_handoff import _TIMES, _load
from ml.retraining.steps import delta_versions, utc


ARCHIVE = "nov-full-20261212"
EVALUATION_START = "2019-11-26T23:50:00Z"
MONTH_END = "2019-12-01T00:00:00Z"


def development(context):
    """The scheduler and cutoff claims still use the active replay ID."""
    replay = context.get("replay_run_id")
    if "replay_sources" not in context:
        return replay
    pins = context["replay_sources"]
    if not isinstance(pins, dict) or not isinstance(pins.get("data_sha256"), str):
        raise ValueError("Missing replay source checksum")
    if (pins.get("training_replay_run_id") != ARCHIVE
            or not isinstance(replay, str) or not re.fullmatch("[A-Za-z0-9_-]+", replay)
            or pins.get("evaluation_replay_run_id") != replay or replay == ARCHIVE
            or context.get("mode") != "demo" or context.get("trigger", "scheduled") != "scheduled"
            or context.get("evaluation_mode", "replay") != "replay"
            or utc(context["cutoff_utc"]) not in {utc(t) for t in _TIMES}
            or not isinstance(pins.get("evaluation_snapshot_id"), str) or not pins["evaluation_snapshot_id"]
            or pins["evaluation_snapshot_id"] == context.get("snapshot_id")
            or not re.fullmatch("[0-9a-f]{64}", pins["data_sha256"])):
        raise ValueError("Unexpected training replay or evaluation binding")
    delta_versions({"delta_versions": pins.get("evaluation_delta_versions")})
    return ARCHIVE


def bind_inventory(inventory, data, cutoff, item):
    """Only the pinned data inventory can activate the split for these three cutoffs."""
    from ml.retraining.recommendation_inputs import interest_batches

    row = data["cutoffs"][cutoff]
    split = "training_replay_run_id" in data
    prior = inventory.settings["cutoffs"]
    if any(("replay_sources" in entry) != split for entry in prior.values()):
        raise ValueError("Replay source contract changed across cutoffs")
    if not split:
        if "evaluation_interest_batches" in row:
            raise ValueError("Missing training replay identity")
        return
    monthly = _load(inventory._ref("evaluation/snapshot/snapshot.json"))
    pins = dict(training_replay_run_id=data["training_replay_run_id"],
                evaluation_replay_run_id=data["replay_run_id"],
                evaluation_snapshot_id=monthly["snapshot_id"],
                evaluation_delta_versions=delta_versions(monthly), data_sha256=item["data_sha256"])
    context = dict(replay_sources=pins, replay_run_id=data["replay_run_id"], mode="demo",
                   cutoff_utc=cutoff, snapshot_id=item["selection"]["snapshot_id"])
    if development(context) != item["selection"]["replay_run_id"]:
        raise ValueError("Wrong training replay for the selected snapshot")
    if not interest_batches(row.get("evaluation_interest_batches")):
        raise ValueError("Missing evaluation interest batches")
    item.update(replay_sources=pins, evaluation_interest_batches=row["evaluation_interest_batches"])


def evaluation_matches(context, meta):
    pins = context.get("replay_sources")
    if "replay_sources" not in context:
        return delta_versions(meta) == context["delta_versions"]
    development(context)
    return (meta.get("replay_run_id") == pins["evaluation_replay_run_id"]
            and utc(meta["observation_start_utc"]) == utc(EVALUATION_START)
            and meta.get("snapshot_id") == pins["evaluation_snapshot_id"]
            and delta_versions(meta) == pins["evaluation_delta_versions"])


def attach_evaluation(inventory, item, sources, hour):
    if "replay_sources" not in item:
        return
    for source in sources.values():
        source["replay_sources"] = item["replay_sources"]
    base = hour + "/recommendation/" + hour + "-evaluation-"
    sources["rec_model"]["evaluation_source"] = dict(
        requests=inventory._ref(base + "requests.review.jsonl"),
        events=inventory._ref(base + "events.parquet"), interest_batches=item["evaluation_interest_batches"])


def validate_source(context, spec, model):
    """Reject missing or added source markers on either model, also on retry."""
    if ("replay_sources" in context) != ("replay_sources" in spec) or (
            context.get("replay_sources") != spec.get("replay_sources")):
        raise ValueError("Model and request replay sources differ")
    if model == "rec_model" and ("evaluation_source" in spec) != ("replay_sources" in context):
        raise ValueError("Expected a matching recommendation evaluation source")
    if "replay_sources" not in context:
        return
    training = development(context)
    if model == "conversion_model":
        if spec["evaluation_snapshot"]["snapshot_id"] != context["replay_sources"]["evaluation_snapshot_id"]:
            raise ValueError("Mismatched evaluation snapshot")
    elif spec["selection"]["replay_run_id"] != training:
        raise ValueError("Mismatched recommendation training replay")


def event_stream(reader, context, evaluation):
    """Select one event timeline. Never use an archive offset in the new replay."""
    spec = reader.spec
    if "replay_sources" not in spec:
        yield from reader.records(spec["events"])
        return
    records = spec["evaluation_source"] if evaluation else spec
    cutoff = utc(context["cutoff_utc"]).timestamp()
    from ml.retraining.recommendation_inputs import instant
    first, end = instant(EVALUATION_START), instant(MONTH_END)
    for row in checked_rows(reader, records["events"], evaluation):
        clock = instant(row["event_time_utc"])
        if evaluation and not first <= clock < end:
            raise ValueError("Event outside the new replay clock")
        if evaluation or clock < cutoff:
            yield row


def checked_rows(reader, ref, evaluation):
    pins = reader.spec["replay_sources"]
    run = pins["evaluation_replay_run_id" if evaluation else "training_replay_run_id"]
    for row in reader.records(ref):
        if (row.get("replay_run_id") != run or row.get("source", "replay") != "replay"
                or row.get("fixture_only", False) is not False):
            raise ValueError("Unexpected replay row in recommendation inputs")
        yield row


def request_stream(reader):
    spec = reader.spec
    if "replay_sources" not in spec:
        yield from reader.records(spec["requests"])
        return
    from ml.retraining.scheduled_replay import windows
    cutoff = spec["binding"]["cutoff_utc"]
    split = utc(spec["validation_start_utc"])
    if split != utc(cutoff) - timedelta(days=6):
        raise ValueError("Unexpected validation boundary for archived requests")
    evaluation = tuple(map(utc, windows(cutoff)["rec_model"]))
    periods = {"training": (utc("2019-11-01T00:00:00Z"), split), "validation": (split, utc(cutoff))}
    for part, valid in ((spec, periods), (spec["evaluation_source"], {"evaluation": evaluation})):
        for row in checked_rows(reader, part["requests"], part is not spec):
            if row.get("split") not in valid:
                raise ValueError("Recommendation request is in the wrong replay split")
            start, end = valid[row["split"]]
            if not start <= utc(row["read_at_utc"]) <= utc(row["truth_final_at_utc"]) < end:
                raise ValueError("Recommendation request or truth outside source interval")
            yield row
