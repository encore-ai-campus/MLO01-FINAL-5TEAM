"""Assemble immutable per-cutoff ML inventories from two separately pinned inputs."""
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ml.conversion_model.storage import digest
from ml.retraining.cutoff_inputs import MODELS, scoped_path, validate_publication
from ml.retraining.replay_baselines import Baselines
from ml.retraining.replay_handoff import _TIMES, _load, _publish, read_catalog
from ml.retraining.replay_materials import ReplayMaterials
from ml.retraining.scheduled_replay import _baseline, _stamp, due_cutoff, read_live, windows
from ml.retraining.steps import delta_versions, utc


def _check_meta(result, replay, cutoff):
    from ml.retraining.replay_sources import evaluation_matches
    buy = result["conversion_model"]
    other = _load({"path": str(Path(buy["evaluation_snapshot"]["snapshot"]) / "snapshot.json"),
                   "sha256": buy["evaluation_snapshot"]["export_sha256"]["snapshot.json"]})
    selected = result["rec_model"]["selection"]
    if (other["source"] != "replay" or other["replay_run_id"] != replay
            or other["snapshot_id"] == selected["snapshot_id"]
            or not evaluation_matches(dict(selected, mode="demo", cutoff_utc=cutoff, replay_run_id=replay,
                                           **{k: buy[k] for k in ("replay_sources",) if k in buy}), other)
            or other["sample"]["user_list_sha256"] != selected["sample_user_list_sha256"]
            or utc(other["complete_before_utc"]) < utc(windows(cutoff)["conversion_model"][1])):
        raise ValueError("Wrong monthly evaluation export")


def _plan(body, replay, cutoff, live):
    inventory = ReplayMaterials(body["export_root"], body["verified_hashes"], body["settings"])
    inventory.verify_files()
    result = inventory(replay, cutoff, live)
    _baseline(result, live)
    _check_meta(result, replay, cutoff)
    return result


def published_plan(root):
    """Lightweight plan_for for the scheduler when the ML producer runs separately."""
    def resolve(replay, cutoff, live):
        body = read_catalog(root, replay, cutoff)
        return None if body is None else _plan(body, replay, cutoff, live)
    return resolve


def _training_end(source, cutoff, context):
    """Reconstruct only input timing using the worker's rankable-group rule, without fitting."""
    from ml.rec_model.price_policy import PRICE_POLICY
    from ml.retraining.recommendation_inputs import FrozenRecommendationInputs, instant
    from ml.retraining.recommendation_stages import checked_stream_timing
    from reco.core import FEATURES

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "timing.json"
        path.write_bytes(json.dumps(dict(source, binding=context), allow_nan=False).encode())
        inputs = FrozenRecommendationInputs(path, digest(path), os.environ["ML_RETRAINING_OUTPUT_ROOT"])
        stream = inputs._stream_fit_queries(context, inputs.requests(), preflight=False)
        bounds = instant(source["validation_start_utc"]), instant(cutoff)
        schema = FEATURES, PRICE_POLICY, set(inputs.sample_users(context))
        timing = checked_stream_timing(stream, bounds, schema)
        return _stamp(utc(timing["training"]["last_raw_session_event_for_rankable_groups_utc"]))


def _schedule(meta, cutoff, row):
    from ml.retraining.recommendation_inputs import interest_batches

    sample = meta["sample"]
    split = _stamp(utc(cutoff) - timedelta(days=6))
    if (meta["source"] != "replay" or utc(meta["complete_before_utc"]) != utc(cutoff)
            or type(sample["basis_points"]) is not int or sample["basis_points"] != 200
            or not interest_batches(row["interest_batches"])):
        raise ValueError("Invalid training boundary, sample or interest evidence")
    training = dict(training_bps={"logistic": sample["basis_points"]}, validation_bps=sample["basis_points"],
                    training_period_utc=[_stamp(utc(meta["observation_start_utc"])), split],
                    validation_period_utc=[split, cutoff])
    if utc(training["training_period_utc"][0]) >= utc(split):
        raise ValueError("Empty training period")
    selection = dict(snapshot_id=meta["snapshot_id"], replay_run_id=meta["replay_run_id"],
                     sample_version=sample["version"], sample_bps=sample["basis_points"],
                     sample_user_list_sha256=sample["user_list_sha256"], delta_versions=delta_versions(meta))
    return dict(run_id=row["run_id"], audit_attempt=row["audit_attempt"], training=training, selection=selection,
                interest_batches=row["interest_batches"], validation_start_utc=split, baselines={})


def _publication(policy, cutoff, live):
    from ml.retraining.recommendation_worker import comparison_policy
    publication = deepcopy(policy["publication"])
    for model in MODELS:
        part = publication[model]
        stem, number = part["deploy_version"].rsplit("-", 1)
        part["deploy_version"] = f"{stem}-{int(number) + _TIMES.index(cutoff)}"
        validate_publication(model, part, live[model]["version"])
    comparison_policy(publication["rec_model"])
    return publication


def _append(inventory, data, policy):
    ml = policy["verified_hashes"]
    files = data["verified_hashes"]
    probes = {p for row in policy["cutoffs"].values() for p in row["probes"].values()}
    if files.keys() & ml.keys() or not probes <= ml.keys():
        raise ValueError("Missing or conflicting ML input evidence")
    for source in (data, policy):
        if source["replay_run_id"] != inventory.settings["replay_run_id"]:
            raise ValueError("Inventory belongs to another replay")
        for name, sha in source["verified_hashes"].items():
            namespace = name.split("/", 1)[0]
            owned = namespace in {"baselines", "relations"} or name in probes
            if namespace == "_ml" or owned != (source is policy) or inventory.files.setdefault(name, sha) != sha:
                raise ValueError("Invalid namespace or conflicting checksums")
    inventory.verify_files()


class ReplayCatalog:
    """Worker-side plan_for. The two refs must come from trusted publishers, never the DAG request."""
    def __init__(self, directory, data_ref, policy_ref, s3):
        self.root = scoped_path(directory)
        self.data_ref = data_ref
        self.policy_ref = policy_ref
        self.s3 = s3

    def _inventory(self, replay, cutoff):
        index = _TIMES.index(cutoff)
        policy_hash = self.policy_ref["sha256"]
        if not index:
            return ReplayMaterials(self.root, {}, dict(replay_run_id=replay, cutoffs={}, policy_sha256=policy_hash))
        previous = read_catalog(self.root, replay, _TIMES[index-1])
        if previous is None:
            return None
        if previous["settings"]["policy_sha256"] != policy_hash:
            raise ValueError("Changed policy during replay")
        return ReplayMaterials(self.root, previous["verified_hashes"], previous["settings"])

    def _assemble(self, inventory, cutoff, live, policy):
        history = inventory.settings["cutoffs"]
        data = _load(self.data_ref)
        _append(inventory, data, policy)
        row = data["cutoffs"][cutoff]
        replay = data["replay_run_id"]
        if (not re.fullmatch("[A-Za-z0-9_-]+", row["run_id"]) or row["run_id"] == replay
                or any(old["run_id"] == row["run_id"] for old in history.values())
                or type(row["audit_attempt"]) is not int or row["audit_attempt"] < 1):
            raise ValueError("Invalid training run or audit attempt")
        meta = _load(inventory._ref(cutoff[11:13] + "/purchase/snapshot/snapshot.json"))
        item = _schedule(meta, cutoff, row)
        if not history and "first_cutoff_claims" in policy:
            from ml.retraining.replay_review import validate_claim_pins
            pins = policy["first_cutoff_claims"]
            validate_claim_pins(pins, item["run_id"], replay, cutoff)
            item["first_cutoff_claims"] = deepcopy(pins)
        timing = policy["cutoffs"][cutoff]
        ready = timing["candidate_relation_ready_at_utc"]
        if not utc(cutoff) <= utc(ready) < utc(windows(cutoff)["rec_model"][0]):
            raise ValueError("Invalid candidate availability")
        if "offline_assumption" in timing:
            item["offline_assumption"] = timing["offline_assumption"]
        previous = next(reversed(history.values())) if history else policy
        item.update(publication=_publication(policy, cutoff, live), relations=deepcopy(previous["relations"]),
                    candidate_relation_ready_at_utc=ready, data_sha256=self.data_ref["sha256"])
        from ml.retraining.replay_sources import bind_inventory
        bind_inventory(inventory, data, cutoff, item)
        for version, times in timing.get("relations", {}).items():
            if version not in policy["relations"] or times["data_cutoff_utc"] != policy["relations"][version]["data_cutoff_utc"]:
                raise ValueError("Only initial relation readiness may vary by cutoff")
            item["relations"][version] = times
        baselines = Baselines(inventory, policy, history, self.s3)
        for model in MODELS:
            baselines.attach(item, cutoff, model, live[model])
        history[cutoff] = item
        rec = inventory(replay, cutoff, live)["rec_model"]
        context = dict(item["selection"], cutoff_utc=cutoff, run_id=item["run_id"],
                       current_version=live["rec_model"]["version"])
        item["selection"]["last_training_event_utc"] = _training_end(rec, cutoff, context)
        return dict(export_root=str(self.root), verified_hashes=inventory.files, settings=inventory.settings)

    def refresh(self, client, schedule, cutoff):
        """Separate worker entry point. The shared scheduler still owns the reservation."""
        if not due_cutoff(client, schedule, cutoff) or self.data_ref is None:
            return None
        live = {model: read_live(self.s3, model) for model in MODELS}
        result = self._prepare(schedule.run, cutoff, live, lambda: due_cutoff(client, schedule, cutoff))
        if result is None or not due_cutoff(client, schedule, cutoff):
            return None
        if live != {m: read_live(self.s3, m) for m in MODELS}:
            raise ValueError("Service changed before scheduler handoff")
        return result

    def __call__(self, replay, cutoff, live):
        return self._prepare(replay, cutoff, live, lambda: True)

    def _prepare(self, replay, cutoff, live, still_due):
        if self.data_ref is None:
            return None
        body = read_catalog(self.root, replay, cutoff)
        if body is not None:
            if (body["settings"]["policy_sha256"] != self.policy_ref["sha256"]
                    or body["settings"]["cutoffs"][cutoff]["data_sha256"] != self.data_ref["sha256"]):
                raise ValueError("Changed source manifest for a sealed cutoff")
            return _plan(body, replay, cutoff, live)
        inventory = self._inventory(replay, cutoff)
        if inventory is None:
            return None
        body = self._assemble(inventory, cutoff, live, _load(self.policy_ref))
        plan = _plan(body, replay, cutoff, live)
        if live != {m: read_live(self.s3, m) for m in MODELS}:
            raise ValueError("Service changed before inventory publication")
        if not still_due():
            return None
        _publish(self.root, replay, cutoff, body)
        return plan
