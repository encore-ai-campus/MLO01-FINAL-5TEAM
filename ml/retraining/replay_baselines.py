"""Extract immutable baselines from the API-confirmed service, never from a winning metric."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ml.retraining.cutoff_inputs import scoped_path
from ml.retraining.scheduled_replay import _pointer
from ml.retraining.service_validation import ServiceValidation
from ml.retraining.steps import utc


def _pin(target, raw):
    """Expose only a complete file, without replacing existing evidence on a retry."""
    if scoped_path(target).resolve() != target:
        raise ValueError("Redirected baseline artifact")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temporary:
        staged = Path(temporary) / "data"
        staged.write_bytes(raw)
        try:
            os.link(staged, target)
        except FileExistsError:
            if target.resolve() != target or target.read_bytes() != raw:
                raise ValueError("Conflicting immutable baseline") from None


def _origin(history, model, live):
    for cutoff, item in reversed(history.items()):
        baseline = item["baselines"][model].get(live["bundle_sha256"])
        if baseline and baseline["version"] == live["version"]:
            return None, baseline
        if any(old["version"] == live["version"] for old in item["baselines"][model].values()):
            raise ValueError("Previously observed version changed its checksum")
        if item["publication"][model]["deploy_version"] == live["version"]:
            return cutoff, item
    if history:
        raise ValueError("Service version was not issued by this replay")
    return None, {}


def _new_relation(item, cutoff, relation):
    from ml.retraining.recommendation_relations import checked_export
    from ml.retraining.recommendation_stages import file_sha

    root = Path(os.environ["ML_RETRAINING_OUTPUT_ROOT"]) / item["run_id"] / "rec_model" / "relations"
    if scoped_path(root).resolve() != root:
        raise ValueError("Redirected relation export")
    if (root / "result.json").resolve() != root / "result.json":
        raise ValueError("Redirected relation result")
    record = json.loads((root / "result.json").read_bytes())
    name = record["bundle"]
    if (not re.fullmatch(r"[A-Za-z0-9_-]+", name) or (root / name).resolve() != root / name
            or set(record["checksums"]) != {"manifest.json", "export_report.json", "neighbors.json", "item_neighbors.csv"}):
        raise ValueError("Unsafe relation export")
    if any((root / name / k).resolve() != root / name / k for k in record["checksums"]):
        raise ValueError("Redirected relation component")
    folder, manifest = checked_export(root, record["input_manifest_sha256"], int(utc(cutoff).timestamp()))
    raw = (folder / "neighbors.json").read_bytes()
    if (manifest["retriever_version"] != relation["retriever_version"]
            or manifest["checksums"]["neighbors.json"] != sha256(raw).hexdigest()
            or file_sha(folder / "item_neighbors.csv") != relation["relation_csv_sha256"]
            or utc(relation["data_cutoff_at"]) != utc(cutoff)):
        raise ValueError("Published relation differs from the completed training export")
    return raw


def _verify_service(s3, model, live):
    pointer, bundle = _pointer(s3, model)
    if (pointer[model + "_version"] != live["version"] or pointer["bundle_sha256"] != live["bundle_sha256"]
            or pointer["bundle_key"] != live["bundle_key"]):
        raise ValueError("The published model changed during refresh")
    return pointer, bundle


class Baselines:
    def __init__(self, inventory, policy, history, s3):
        self.inventory = inventory
        self.policy = policy
        self.history = history
        self.s3 = s3

    def _add(self, name, raw):
        target = self.inventory.root / name
        if not target.resolve().is_relative_to(self.inventory.root / "_ml"):
            raise ValueError("Generated replay artifacts must stay under _ml")
        checksum = sha256(raw).hexdigest()
        if self.inventory.files.setdefault(name, checksum) != checksum:
            raise ValueError("Conflicting baseline checksums")
        _pin(target, raw)
        return self.inventory._ref(name)

    def _service(self, pointer, context, cutoff, version):
        from ml.trial_registry import read_trial
        from mlops.model_versions import feature, relation_ready

        model = context["model"]
        probe = self.inventory._ref(self.policy["cutoffs"][cutoff]["probes"][model])
        settings = dict(model_info_url=os.environ["MODEL_VERSION_API"].rstrip("/") + "/internal/model-version/" + model,
                        token_file=os.environ.get("MODEL_VERSION_TOKEN_FILE", "/run/secrets/recommendation_token"),
                        probe_inputs=probe)
        observed = feature(pointer, model)
        loaded = read_trial(self.s3, os.environ["MODEL_BUCKET"], pointer, relation_ready)
        scores = ServiceValidation(settings).measure(context, loaded, observed)
        record = dict(context, source="deployed-input-probe", status="pass", live_feature_version=observed,
                      checked_at_utc=datetime.now(timezone.utc).isoformat(), bundle_sha256=version,
                      probe_sha256=probe["sha256"], measurement=scores)
        raw = (json.dumps(record, sort_keys=True, allow_nan=False) + "\n").encode()
        name = f"_ml/{context['run_id']}/{model}/{sha256(raw).hexdigest()}.json"
        settings["online_evidence"] = self._add(name, raw)
        if model == "rec_model":
            ServiceValidation(settings).recommendation_request(context)
        return settings

    def _purchase(self, record, bundle, live):
        folder = record["folder"]
        raw = bundle["model_json"].encode()
        if sha256(raw).hexdigest() != live["model_sha256"] or bundle.get("calibration") != live["calibration"]:
            raise ValueError("Inconsistent service purchase model")
        self._add(folder + "/logistic.json", raw)
        if live["calibration"] is not None:
            record["calibration"] = folder + "/calibration.json"
            self._add(record["calibration"], (json.dumps(live["calibration"], allow_nan=False) + "\n").encode())

    def _mode(self, bundle, live, initial):
        from ml.retraining.ranking_selection import SELECTION_FILE
        from ml.trial_registry import object_bytes
        checksum = bundle["checksums"].get(SELECTION_FILE)
        if checksum is None:
            if initial and self.policy.get("initial_mode") in ("hybrid", "rules"):
                return self.policy["initial_mode"]
            raise ValueError("Missing confirmed baseline ranking selection")
        key = live["bundle_key"].rsplit("/", 1)[0] + "/" + SELECTION_FILE
        raw, _ = object_bytes(self.s3, os.environ["MODEL_BUCKET"], key)
        selected = json.loads(raw)
        if (sha256(raw).hexdigest() != checksum or selected["rec_model_version"] != live["version"]
                or selected["mode"] not in ("hybrid", "rules")):
            raise ValueError("Invalid bundled ranking selection")
        self._add(f"_ml/rec_model/{live['bundle_sha256']}/{SELECTION_FILE}", raw)
        return selected["mode"]

    def _recommendation(self, record, bundle, live, item):
        from ml.trial_registry import object_bytes
        key = live["bundle_key"].rsplit("/", 1)[0] + "/ranker.txt"
        raw, _ = object_bytes(self.s3, os.environ["MODEL_BUCKET"], key)
        if sha256(raw).hexdigest() != live["ranker_sha256"] or bundle["settings"]["ranker_version"] != live["ranker_sha256"]:
            raise ValueError("Changed deployed ranker")
        self._add(record["folder"] + "/ranker.txt", raw)
        version = live["retriever_version"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", version) or version in (".", ".."):
            raise ValueError("Unsafe relation version")
        cutoff, origin = _origin(self.history, "rec_model", live)
        ready = origin["candidate_relation_ready_at_utc"] if cutoff else origin.get("ready_at_utc", self.policy["ready_at_utc"])
        if not cutoff and version in self.policy["relations"]:
            ready = self.policy["cutoffs"][item["training"]["validation_period_utc"][1]].get("ready_at_utc", ready)
        if version not in item["relations"]:
            if not cutoff:
                raise ValueError("Missing baseline relation")
            data = _new_relation(origin, cutoff, bundle["relation"])
            self._add(f"_ml/relations/{version}/neighbors.json", data)
            item["relations"][version] = dict(data_cutoff_utc=cutoff, ready_at_utc=ready)
        mode = self._mode(bundle, live, not cutoff)
        timing = item["relations"][version]
        if (utc(timing["data_cutoff_utc"]) > utc(timing["ready_at_utc"])
                or utc(ready) < utc(timing["ready_at_utc"])):
            raise ValueError("Baseline predates its own relation")
        record.update(mode=mode, retriever_version=version, ready_at_utc=ready)

    def attach(self, item, cutoff, model, live):
        pointer, bundle = _verify_service(self.s3, model, live)
        digest = live["bundle_sha256"]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid live digest")
        record = dict(version=live["version"], folder=f"_ml/{model}/{digest}")
        if model == "conversion_model":
            _origin(self.history, model, live)
            self._purchase(record, bundle, live)
        else:
            self._recommendation(record, bundle, live, item)
        context = dict(run_id=item["run_id"], model=model, current_version=live["version"],
                       replay_run_id=self.policy["replay_run_id"])
        record["service_validation"] = self._service(pointer, context, cutoff, digest)
        item["baselines"][model] = {digest: record}
