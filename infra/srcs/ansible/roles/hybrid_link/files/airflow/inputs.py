"""Collect the files read by the existing train and compare callbacks on the shared PVC."""

import json
import re
import stat
from pathlib import Path


SNAPSHOT_FILES = ("snapshot.json", "observations.jsonl", "visits.jsonl", "truth.jsonl")
MODELS = ("rec_model", "conversion_model")


class _TrainingInputs:
    """Track the allowed files for a single run and model."""

    def __init__(self, shared, output, prepared):
        self.shared = shared
        self.output = output
        self.prepared = prepared
        self.files = set()

    def _checked_stat(self, path):
        if not path.is_relative_to(self.shared / "inputs") and not path.is_relative_to(self.output):
            raise ValueError("Training input outside the ML directories")
        current = self.shared
        for part in path.relative_to(self.shared).parts:
            if (part.startswith(".") or "\\" in part
                    or re.search(r"(^|[._-])(logs?|secrets?|credentials?|tokens?)([._-]|$)", part, re.I)):
                raise ValueError("Invalid training input path")
            current /= part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("Linked training input")
        if path == self.prepared and not stat.S_ISDIR(info.st_mode):
            raise ValueError("Missing prepared model directory")
        return info

    def collect(self, path, *, tree=False):
        info = self._checked_stat(path)
        if tree and stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                self.collect(child, tree=True)
        elif (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
              and path.suffix.lower() not in {".log", ".pem", ".key", ".env"}):
            self.files.add(path)
        else:
            raise ValueError("Expected a regular training artifact")
        return path

    def artifact(self, ref, base=None):
        path = Path(ref["path"] if isinstance(ref, dict) else ref)
        return self.collect(base / path if base else path)

    def document(self, ref, base=None):
        path = self.artifact(ref, base)
        return path.parent, json.loads(path.read_bytes())

    def samples(self, ref, base=None):
        folder, manifest = self.document(ref, base)
        for tier in manifest["tiers"]:
            self.artifact(tier["users_file"], folder)

    def release(self, ref):
        folder, manifest = self.document(ref)
        self.artifact(manifest["user_file"]["file"], folder)

    def snapshot(self, folder):
        for name in SNAPSHOT_FILES:
            self.artifact(Path(folder) / name)

    def manifests(self, context, env):
        model = context["model"]
        # checked_pair opens both manifests and both sample manifests for every cutoff task.
        if context.get("input_mode") == "cutoff_manifests":
            self.artifact(context["input_check"])
            if "performance_input" in context:
                self.artifact(context["performance_input"]["report"])
            manifests = {name: self.document(context["input_manifests"][name]) for name in MODELS}
            parent, rec = manifests["rec_model"]
            self.samples(rec["sample_manifest"], parent)
            worker = manifests["conversion_model"][1]["worker_inputs"]
            self.samples(worker["samples"])
            base, spec = manifests[model]
            return base, spec, worker
        if model == "rec_model":
            base, spec = self.document(env["ML_RECOMMENDATION_INPUT_MANIFEST"])
            self.samples(spec["sample_manifest"], base)
            return base, spec, None
        base, spec = self.document(env["ML_CONVERSION_RUN_SPEC"])
        self.samples(env["ML_CONVERSION_SAMPLES"])
        worker = {name: env.get("ML_CONVERSION_" + name.upper())
                  for name in ("snapshot", "team_labels", "confirmations")}
        return base, spec, worker

    def quality(self, context, frozen):
        # Fixed official inputs include separately pinned Parquet quality evidence.
        source = frozen.get("request", context)
        if "quality_receipt" in source:
            _, receipt = self.document(source["quality_receipt"])
            self.release(receipt["official_release"])
            for item in receipt["sources"]:
                self.artifact(item["artifact"])
                for report in item["reports"]:
                    self.artifact(report["artifact"])

    def recommendation(self, base, spec):
        for name in ("events", "requests"):
            self.artifact(spec[name], base)
        for relation in spec["relations"].values():
            self.artifact(relation["neighbors"], base)
        if "ranker" in spec["current_bundle"]:
            self.artifact(spec["current_bundle"]["ranker"], base)

    def preparation(self, spec, worker):
        if "official_preparation" in spec:
            official = spec["official_preparation"]
            self.artifact(official["source_spec"])
            folder, report = self.document(official["preparation"])
            for path in report["source_sha256"]:
                self.artifact(path)
            for split in report["purchase"].values():
                self.artifact(split["file"], folder)
        else:
            self.snapshot(worker["snapshot"])
            for name in ("team_labels", "confirmations"):
                if worker.get(name):
                    self.artifact(worker[name])

    def conversion(self, spec, worker, frozen):
        for baseline in spec["baseline_models"].values():
            for path in baseline.values():
                self.artifact(path)
        if frozen:
            self.release(frozen["official_manifest"])
            self.artifact(frozen["current_training"])
        self.preparation(spec, worker)
        if "evaluation_snapshot" in spec:
            evaluation = spec["evaluation_snapshot"]
            self.snapshot(evaluation["snapshot"])
            for name in ("quality_audit", "team_labels", "confirmations"):
                self.artifact(evaluation[name])


def input_paths(shared: Path, context: dict, env: dict) -> list[Path]:
    """Keep absolute paths for the worker. Only the prepared model directory is recursive."""
    model, run = context["model"], context["run_id"]
    if model not in MODELS or not re.fullmatch(r"[A-Za-z0-9_-]+", run):
        raise ValueError("Invalid training model or run ID")
    output = shared / "retraining"
    if (not shared.is_absolute() or shared == shared.parent or shared.resolve(strict=True) != shared
            or Path(env["ML_RETRAINING_OUTPUT_ROOT"]) != output):
        raise ValueError("Expected the Airflow shared mount and its retraining directory")
    prepared = output / run / model
    inputs = _TrainingInputs(shared, output, prepared)
    base, spec, worker = inputs.manifests(context, env)
    frozen = context.get("frozen_input", {})
    inputs.quality(context, frozen)
    if model == "rec_model":
        inputs.recommendation(base, spec)
    else:
        inputs.conversion(spec, worker, frozen)
    inputs.collect(prepared, tree=True)
    return sorted(inputs.files)
