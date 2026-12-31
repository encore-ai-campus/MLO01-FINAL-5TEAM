"""Resolve scheduled ML materials from a pinned, replay-specific export inventory."""
from copy import deepcopy
from pathlib import Path
import re

from ml.conversion_model.storage import read_json
from ml.retraining.cutoff_inputs import scoped_path, verified_file
from ml.retraining.steps import training_commit, utc


class ReplayMaterials:
    """Callable plan_for. One trusted export root and inventory, never a search by modification time."""

    def __init__(self, directory, files, settings):
        self.root = scoped_path(directory)
        if self.root.resolve() != self.root or not self.root.is_dir():
            raise ValueError("Expected the original replay export directory")
        self.files = dict(files)
        self.settings = deepcopy(settings)

    def verify_files(self):
        """Validate even the pinned artifacts not consumed by this particular model."""
        for name in self.files:
            verified_file(self._ref(name))

    def _ref(self, name):
        path = Path(name)
        checksum = self.files.get(name)
        if (path.is_absolute() or path.as_posix() != name or ".." in path.parts
                or not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum)):
            raise ValueError("Missing or invalid replay export reference")
        target = self.root / path
        if not target.is_file() or target.resolve() != target or not target.is_relative_to(self.root):
            raise ValueError("Missing or redirected replay export")
        return {"path": str(target), "sha256": checksum}

    def _purchase_files(self, stem, replay):
        from ml.conversion_model.workflows.train_october import SNAPSHOT_FILES

        folder = stem + "/snapshot"
        refs = {k: self._ref(folder + "/" + k) for k in SNAPSHOT_FILES}
        meta = read_json(verified_file(refs["snapshot.json"]))
        if meta["replay_run_id"] != replay:
            raise ValueError("Snapshot is from a different replay")
        inputs = {"snapshot": str(self.root / folder),
                  "team_labels": self._ref(stem + "/team_labels.parquet"),
                  "confirmations": self._ref(stem + "/confirmations.jsonl")}
        return inputs, {k: v["sha256"] for k, v in refs.items()}, meta

    def _models(self, current):
        folder = current.get("folder", "baselines/current")
        files = {"current": {"model": folder + "/logistic.json"},
                 "lightgbm": {"model": "baselines/lightgbm/lightgbm.txt",
                              "preprocessor": "baselines/lightgbm/preprocessor.json"},
                 "cart": {"rates": "baselines/cart/rates.json"}}
        if "calibration" in current:
            files["current"]["calibration"] = current["calibration"]
        refs = {m: {k: self._ref(name) for k, name in spec.items()} for m, spec in files.items()}
        return {key: {m: {k: ref[field] for k, ref in spec.items()} for m, spec in refs.items()}
                for key, field in (("baseline_models", "path"), ("baseline_sha256", "sha256"))}

    def _purchase(self, item, cutoff, current):
        replay = self.settings["replay_run_id"]
        training = item.get("replay_sources", {}).get("training_replay_run_id", replay)
        inputs, hashes, meta = self._purchase_files(cutoff[11:13] + "/purchase", training)
        evaluation, other, monthly = self._purchase_files("evaluation", replay)
        choice = item["selection"]
        if (choice["replay_run_id"] != training or choice["snapshot_id"] != meta["snapshot_id"]
                or utc(meta["complete_before_utc"]) != utc(cutoff)):
            raise ValueError("Recommendation or purchase data differs from the scheduled replay")
        worker = dict(snapshot=inputs.pop("snapshot"), samples=self._ref("sample/manifest.json"), **inputs)
        separate = dict(snapshot=evaluation.pop("snapshot"), snapshot_id=monthly["snapshot_id"],
                        export_sha256=other, quality_audit=self._ref("evaluation/quality-audit.json"), **evaluation)
        return dict(export_sha256=hashes, training=item["training"], evaluation_snapshot=separate,
                    worker_inputs=worker, **self._models(current))

    def _neighbors(self, version):
        # Original exports are read-only. A new version is pinned by the ML writer.
        relative = f"relations/{version}/neighbors.json"
        names = [name for name in (relative, "_ml/" + relative) if name in self.files]
        if len(names) != 1:
            raise ValueError("Expected exactly one pinned relation for this version")
        return self._ref(names[0])

    def _recommendation(self, item, hour, baseline):
        base = hour + "/recommendation/" + hour + "-"
        bundle = {k: baseline[k] for k in ("version", "retriever_version", "mode")}
        bundle["ranker"] = self._ref(baseline.get("folder", "baselines/recommendation") + "/ranker.txt")
        bundle["ready_at_utc"] = baseline["ready_at_utc"]
        relations = {version: dict(neighbors=self._neighbors(version), **timing)
                     for version, timing in item["relations"].items()}
        if bundle["retriever_version"] not in relations:
            raise ValueError("Missing current relation")
        return dict(sample_manifest=self._ref("sample/manifest.json"),
                    requests=self._ref(base + "requests.review.jsonl"), relations=relations,
                    current_bundle=bundle, validation_start_utc=item["validation_start_utc"],
                    events=self._ref(base + "events.parquet"), interest_batches=item["interest_batches"],
                    selection=item["selection"])

    def __call__(self, replay, cutoff, live):
        if (replay != self.settings["replay_run_id"]
                or not re.fullmatch(r"2019-11-27T(?:00|06|12):00:00Z", cutoff)):
            raise ValueError("Unknown demo replay or cutoff")
        try:
            item = self.settings["cutoffs"][cutoff]
            current = {m: _active(item, m, live[m]) for m in ("conversion_model", "rec_model")}
            sources = {"conversion_model": self._purchase(item, cutoff, current["conversion_model"]),
                       "rec_model": self._recommendation(item, cutoff[11:13], current["rec_model"])}
            from ml.retraining.replay_sources import attach_evaluation
            attach_evaluation(self, item, sources, cutoff[11:13])
            _bind_runtime(sources, item, current)
            if "first_cutoff_claims" in item:
                from ml.retraining.replay_review import validate_claim_pins
                pins = item["first_cutoff_claims"]
                validate_claim_pins(pins, item["run_id"], replay, cutoff)
                sources["first_cutoff_claims"] = pins
            return deepcopy(dict(run_id=item["run_id"], audit_attempt=item["audit_attempt"], **sources))
        except (KeyError, TypeError) as exc:
            raise ValueError("Incomplete cutoff metadata or missing active model evidence") from exc


def _bind_runtime(sources, item, current):
    commit = training_commit({})
    for model, source in sources.items():
        source["code_version"] = commit
        source["publication"] = item["publication"][model]
        if model == "rec_model":
            source["candidate_relation_ready_at_utc"] = item["candidate_relation_ready_at_utc"]
            if "offline_assumption" in item:
                source["offline_assumption"] = item["offline_assumption"]
        source["service_validation"] = current[model]["service_validation"]


def _active(item, model, live):
    record = item["baselines"][model][live["bundle_sha256"]]
    if (record["version"] != live["version"] or model == "rec_model"
            and record["retriever_version"] != live["retriever_version"]):
        raise ValueError("Model evidence or relation differs from active service")
    return record
