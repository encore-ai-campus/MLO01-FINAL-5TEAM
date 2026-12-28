"""Collect the files read by the existing train and compare callbacks on the shared PVC."""

import json
import re
import stat
from pathlib import Path


SNAPSHOT_FILES = ("snapshot.json", "observations.jsonl", "visits.jsonl", "truth.jsonl")
MODELS = ("rec_model", "conversion_model")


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
    files = set()

    def collect(path, *, tree=False):
        if not path.is_relative_to(shared / "inputs") and not path.is_relative_to(output):
            raise ValueError("Training input outside the ML directories")
        current = shared
        for part in path.relative_to(shared).parts:
            if (part.startswith(".") or "\\" in part
                    or re.search(r"(^|[._-])(logs?|secrets?|credentials?|tokens?)([._-]|$)", part, re.I)):
                raise ValueError("Invalid training input path")
            current /= part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("Linked training input")
        if path == prepared and not stat.S_ISDIR(info.st_mode):
            raise ValueError("Missing prepared model directory")
        if tree and stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                collect(child, tree=True)
        elif (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
              and path.suffix.lower() not in {".log", ".pem", ".key", ".env"}):
            files.add(path)
        else:
            raise ValueError("Expected a regular training artifact")
        return path

    def artifact(ref, base=None):
        path = Path(ref["path"] if isinstance(ref, dict) else ref)
        return collect(base / path if base else path)

    def document(ref, base=None):
        path = artifact(ref, base)
        return path.parent, json.loads(path.read_bytes())

    def samples(ref, base=None):
        folder, manifest = document(ref, base)
        for tier in manifest["tiers"]:
            artifact(tier["users_file"], folder)

    def release(ref):
        folder, manifest = document(ref)
        artifact(manifest["user_file"]["file"], folder)

    def snapshot(folder):
        for name in SNAPSHOT_FILES:
            artifact(Path(folder) / name)

    # checked_pair opens both manifests and both sample manifests for every cutoff task.
    cutoff = context.get("input_mode") == "cutoff_manifests"
    if cutoff:
        artifact(context["input_check"])
        if "performance_input" in context:
            artifact(context["performance_input"]["report"])
        manifests = {name: document(context["input_manifests"][name]) for name in MODELS}
        parent, rec = manifests["rec_model"]
        samples(rec["sample_manifest"], parent)
        worker = manifests["conversion_model"][1]["worker_inputs"]
        samples(worker["samples"])
        base, spec = manifests[model]
    elif model == "rec_model":
        base, spec = document(env["ML_RECOMMENDATION_INPUT_MANIFEST"])
        samples(spec["sample_manifest"], base)
    else:
        base, spec = document(env["ML_CONVERSION_RUN_SPEC"])
        samples(env["ML_CONVERSION_SAMPLES"])
        worker = {name: env.get("ML_CONVERSION_" + name.upper())
                  for name in ("snapshot", "team_labels", "confirmations")}

    # Fixed official inputs include separately pinned Parquet quality evidence.
    frozen = context.get("frozen_input", {})
    source = frozen.get("request", context)
    if "quality_receipt" in source:
        _, receipt = document(source["quality_receipt"])
        release(receipt["official_release"])
        for item in receipt["sources"]:
            artifact(item["artifact"])
            for report in item["reports"]:
                artifact(report["artifact"])

    if model == "rec_model":
        for name in ("events", "requests"):
            artifact(spec[name], base)
        for relation in spec["relations"].values():
            artifact(relation["neighbors"], base)
        if "ranker" in spec["current_bundle"]:
            artifact(spec["current_bundle"]["ranker"], base)
    else:
        for baseline in spec["baseline_models"].values():
            for path in baseline.values():
                artifact(path)
        if frozen:
            release(frozen["official_manifest"])
            artifact(frozen["current_training"])
        if "official_preparation" in spec:
            official = spec["official_preparation"]
            artifact(official["source_spec"])
            folder, report = document(official["preparation"])
            for path in report["source_sha256"]:
                artifact(path)
            for split in report["purchase"].values():
                artifact(split["file"], folder)
        else:
            snapshot(worker["snapshot"])
            for name in ("team_labels", "confirmations"):
                if worker.get(name):
                    artifact(worker[name])
        if "evaluation_snapshot" in spec:
            evaluation = spec["evaluation_snapshot"]
            snapshot(evaluation["snapshot"])
            for name in ("quality_audit", "team_labels", "confirmations"):
                artifact(evaluation[name])

    collect(prepared, tree=True)
    return sorted(files)
