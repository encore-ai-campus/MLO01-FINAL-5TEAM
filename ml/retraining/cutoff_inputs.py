"""Build and verify paired per-cutoff replay inputs without scheduling or training."""

from datetime import datetime
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ml.conversion_model.storage import digest
from ml.retraining.evaluation_provenance import input_commit, object_sha
from ml.retraining.steps import conversion_window, delta_versions, recommendation_window, run_inputs


MODE = "cutoff_manifests"
MODELS = ("conversion_model", "rec_model")
ENVELOPE = {"input_mode", "input_manifests", "input_check"}
IDENTITY = ("run_id", "replay_run_id", "snapshot_id", "delta_versions", "sample_version", "cutoff_utc")


def validate_publication(model, publication, current_version):
    """Reject unusable publication metadata before sealing either model's inputs."""
    prefix = {"conversion_model": "conversion", "rec_model": "rec"}[model]
    if not isinstance(publication, dict):
        raise ValueError(f"Missing {model} publication")
    version = publication.get("deploy_version")
    feature = publication.get("feature_version")
    if (not isinstance(version, str) or not re.fullmatch(prefix + r"-\d{4}\.\d{2}\.\d{2}-[1-9]\d*", version)
            or version == current_version or not isinstance(feature, str) or not feature.strip()):
        raise ValueError(f"Expected a distinct {prefix} deployment version and feature definition")
    datetime.strptime(version.split("-")[1], "%Y.%m.%d")


def per_cutoff(request):
    required = os.environ.get("ML_REQUIRE_CUTOFF_MANIFESTS", "0")
    if required not in {"0", "1"}:
        raise ValueError("ML_REQUIRE_CUTOFF_MANIFESTS must be 0 or 1")
    if not ENVELOPE.intersection(request):
        if required == "1":
            raise ValueError("Both cutoff manifests and their input check are required")
        return False
    if request.get("input_mode") != MODE:
        raise ValueError("Incomplete or unknown per-cutoff input mode")
    if any(os.environ.get(f"ML_RECOMMENDATION_{action}_RESUME_{field}")
           for action in ("REGISTRATION", "EVALUATION") for field in ("SPEC", "SHA256")):
        raise ValueError("A new replay cutoff cannot resume a saved run")
    return True


def _mount():
    # Trust only the existing ML mount. Never take the root from the DAG request.
    output = Path(os.environ["ML_RETRAINING_OUTPUT_ROOT"])
    fixed = (os.environ.get("ML_CONVERSION_RUN_SPEC"), os.environ.get("ML_RECOMMENDATION_INPUT_MANIFEST"))
    # With no complete fixed configuration, never infer a wider root from a lone path.
    configured = [output, *map(Path, fixed)] if all(fixed) else [output]
    if not all(p.is_absolute() for p in configured):
        raise ValueError("Expected absolute ML mount settings")
    return Path(os.path.commonpath([p.resolve() for p in configured]))


def scoped_path(path, root=None):
    root = _mount() if root is None else root
    path = Path(path)
    if (root == root.parent or not path.is_absolute() or ".." in path.parts
            or not path.resolve().is_relative_to(root)):
        raise ValueError("Input path must stay under the shared ML mount")
    return path


def artifact_path(ref):
    if (not isinstance(ref, dict) or set(ref) != {"path", "sha256"}
            or not isinstance(ref["path"], str) or not isinstance(ref["sha256"], str)
            or not re.fullmatch("[0-9a-f]{64}", ref["sha256"])):
        raise ValueError("Expected an absolute input path and SHA-256")
    return scoped_path(ref["path"])


def verified_file(ref):
    path = artifact_path(ref)
    if not path.is_file() or digest(path) != ref["sha256"]:
        raise ValueError(f"Missing or changed worker input: {path.name}")
    return path


def _check_paths(model, spec, folder):
    from ml.retraining.model_inputs import checked_manifest
    root = _mount()
    if model == "conversion_model":
        inputs = spec["worker_inputs"]
        snapshot = scoped_path(inputs["snapshot"])
        from ml.conversion_model.workflows.train_october import SNAPSHOT_FILES
        for name in SNAPSHOT_FILES:
            scoped_path(snapshot / name, root)
        for baseline in spec["baseline_models"].values():
            for path in baseline.values():
                scoped_path(path, root)
        sample = inputs["samples"]
    else:
        sample = spec["sample_manifest"]
        if "serving_check_path" in spec:
            scoped_path(folder / spec["serving_check_path"])
    # Nested artifacts (including user-list files) are opened by the original readers.
    def check(value):
        if isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, dict):
            if "path" in value:
                scoped_path(folder / value["path"], root)
            for item in value.values():
                check(item)
    check(spec)
    sample_path = scoped_path(folder / sample["path"])
    for tier in checked_manifest({**sample, "path": str(sample_path)})["tiers"]:
        scoped_path(sample_path.parent / tier["users_file"])
    if "service_validation" in spec:
        settings = spec["service_validation"]
        address = os.environ["MODEL_VERSION_API"].rstrip("/") + "/internal/model-version/" + model
        token_file = os.environ.get("MODEL_VERSION_TOKEN_FILE", "/run/secrets/recommendation_token")
        if (settings.get("model_info_url") != address or settings.get("token_env") is not None
                or settings.get("token_file") != token_file):
            raise ValueError("The request cannot change the deployed model API or authentication")
        for field in ("online_evidence", "probe_inputs"):
            artifact_path(settings[field])


def verify_attempt(request, audit):
    attempt = request.get("audit_attempt")
    if (type(attempt) is not int or attempt < 1 or not isinstance(audit, dict)
            or type(audit.get("attempt")) is not int or audit["attempt"] != attempt):
        raise ValueError("Quality audit attempt differs from the replay request")


def _check_replay_coverage(request, specs):
    """Explain a short shared export before either adapter parses its rows. Never grant a pass."""
    from ml.conversion_model.storage import read_json
    from ml.conversion_model.workflows.train_october import SNAPSHOT_FILES
    from ml.retraining.steps import utc, validate_quality_audit
    from scripts.team_sample_manifest import load_samples

    purchase = specs["conversion_model"]
    if "evaluation_snapshot" in purchase:
        # The training snapshot deliberately stops at the cutoff. The purchase
        # adapter checks the separate evaluation export and its own audit.
        return
    inputs = purchase["worker_inputs"]
    folder = scoped_path(inputs["snapshot"])
    snapshot = {"path": str(folder / "snapshot.json"), "sha256": purchase["export_sha256"]["snapshot.json"]}
    meta = read_json(verified_file(snapshot))
    start, end = conversion_window(request["cutoff_utc"], purchase["evaluation_period_utc"])
    complete = utc(meta["complete_before_utc"])
    if complete >= end:
        return

    # Do not report a coverage failure for mismatched evidence. The common gate
    # has already checked both manifest hashes, identities and nested path scope.
    audit = purchase["quality_audit"]
    validate_quality_audit(audit, request["run_id"], request["snapshot_id"])
    if (meta.get("snapshot_id") != request["snapshot_id"]
            or meta.get("replay_run_id", request["replay_run_id"]) != request["replay_run_id"]
            or delta_versions(meta) != delta_versions(request) or delta_versions(audit) != delta_versions(request)
            or utc(meta["observation_start_utc"]) >= complete):
        raise ValueError("Invalid replay snapshot or audit for coverage check")
    if {name: digest(folder / name) for name in SNAPSHOT_FILES} != purchase["export_sha256"]:
        raise ValueError("Team export differs from pinned snapshot")
    verified_file(inputs["team_labels"])
    if "confirmations" in inputs:
        verified_file(inputs["confirmations"])
    sample = load_samples(verified_file(inputs["samples"]))[200]
    rec = specs["rec_model"]
    root = artifact_path(request["input_manifests"]["rec_model"]).parent

    def checked_rec_file(ref):
        return verified_file({**ref, "path": str(root / ref["path"])})

    rec_sample = load_samples(checked_rec_file(rec["sample_manifest"]))[200]
    if (sample.version != request["sample_version"] or sample != rec_sample
            or meta.get("sample", sample.identity()) != sample.identity()):
        raise ValueError("Different replay sample for coverage check")
    checked_rec_file(rec["events"])
    checked_rec_file(rec["requests"])
    raise ValueError(f"Insufficient replay coverage: complete_before_utc={complete.isoformat()}, "
                     f"purchase evaluation requires [{start.isoformat()}, {end.isoformat()}); "
                     "no successful paired input check")


def _binding(context, fields):
    bound = {key: context[key] for key in fields}
    if "replay_sources" in context:
        bound["replay_sources"] = context["replay_sources"]
    return bound


def _identity(request, *, service_model=None):
    from ml.retraining.model_inputs import checked_manifest
    refs = request.get("input_manifests")
    if (not per_cutoff(request) or not isinstance(refs, dict) or set(refs) != set(MODELS)
            or {"input_format", "frozen_input", "ml_input_binding"}.intersection(request)
            or not isinstance(request.get("replay_run_id"), str) or not request["replay_run_id"]):
        raise ValueError("A replay and both cutoff input manifests are required")
    delta_versions(request)
    if type(request.get("audit_attempt")) is not int or request["audit_attempt"] < 1:
        raise ValueError("A positive quality audit attempt is required")
    models = (service_model,) if service_model else MODELS
    specs = {}
    for model in models:
        ref = refs[model]
        path = artifact_path(ref)
        spec = checked_manifest(ref)
        from ml.retraining.replay_sources import validate_source
        validate_source(request, spec, model)
        source = spec["request" if model == "conversion_model" else "binding"]
        keys = IDENTITY if model == "conversion_model" else IDENTITY[1:]
        if (not isinstance(source, dict) or "frozen_input" in source or "input_format" in source
                or source.get("replay_sources") != request.get("replay_sources")
                or source.get("run_id", request["run_id"]) != request["run_id"]
                or any(source.get(k) != request[k] for k in keys)
                or delta_versions(source) != request["delta_versions"]):
            raise ValueError(f"{model} input belongs to a different replay, cutoff, source or sample")
        validate_publication(model, spec.get("publication"), source.get("current_version"))
        if model == "conversion_model":
            verify_attempt(request, spec.get("quality_audit"))
            verify_attempt(source, spec.get("quality_audit"))
        if "models" in request or request.get("model") == model:
            overrides = request["models"][model] if "models" in request else {}
            expected = {**request, **overrides}
            if (source["current_version"] != expected["current_version"]
                    or spec["evaluation_period_utc"] != expected["evaluation_period_utc"]):
                raise ValueError(f"{model} input belongs to a different model or evaluation period")
        _check_paths(model, spec, path.parent)
        specs[model] = spec
    # Service verification and rollback intentionally use only the model's own files.
    if service_model is None:
        original = specs["conversion_model"]["request"]
        if "performance_input" in original or "performance_input" in request:
            from ml.retraining.performance_start import verify_pinned_request
            verify_pinned_request(request, original, specs["rec_model"])
        if "models" in request and "input_check" not in request:
            _check_replay_coverage(request, specs)
    return _binding(request, (*IDENTITY, "audit_attempt", "input_manifests"))


def service_manifest(context):
    """Do not depend on the peer's files when checking or restoring a published version."""
    model = context["model"]
    if model not in MODELS:
        raise ValueError("Unknown service model")
    return _identity(context, service_model=model)["input_manifests"][model]


def _check_counts(model, counts, targets):
    if model == "conversion_model":
        field, keys = "conversion_sessions_per_label", ("purchase_visits", "nonpurchase_visits")
    else:
        field, keys = "rec_purchase_requests", ("requests_with_truth",)
    minimum = targets["T-RET-02"][field]
    if type(minimum) is not int or minimum < 1:
        raise ValueError(f"Invalid T-RET-02.{field}")
    if not isinstance(counts, dict) or set(counts) != set(keys):
        raise ValueError(f"Missing evaluation counts for {model}")
    for key in keys:
        value = counts[key]
        if type(value) is not int or value < minimum:
            raise ValueError(f"{model}: {key}={value!r} below T-RET-02.{field}={minimum}")


def checked_pair(request, *, audit=None, targets=None):
    """Check both references before either model is released, including on retries."""
    from ml.retraining.model_inputs import checked_manifest
    identity = _identity(request)
    artifact_path(request.get("input_check"))
    record = checked_manifest(request["input_check"])
    if (not isinstance(record, dict) or any(record.get(k) != v for k, v in identity.items())
            or not isinstance(record.get("checks"), dict) or set(record["checks"]) != set(MODELS)
            or not isinstance(record.get("sample_user_list_sha256"), str)
            or not re.fullmatch("[0-9a-f]{64}", record["sample_user_list_sha256"])):
        raise ValueError("The paired input check belongs to another request or sample")
    delta_versions(record)
    if type(record["audit_attempt"]) is not int:
        raise ValueError("Invalid paired quality audit attempt")
    for name, actual in (("audit", audit), ("targets", targets)):
        expected = record.get(name + "_sha256")
        if (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected)
                or (actual is not None and object_sha(actual) != expected)):
            raise ValueError(f"The paired input check used different {name}")
    if targets is None:
        from ml.retraining.steps import load_targets
        targets = load_targets()
    for model, check in record["checks"].items():
        if (not isinstance(check, dict) or check.get("status") != "pass"
                or not isinstance(check.get("selection_sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", check["selection_sha256"])):
            raise ValueError(f"Missing successful input check for {model}")
        _check_counts(model, check.get("evaluation_counts"), targets)
        if "models" in request or request.get("model") == model:
            overrides = request["models"][model] if "models" in request else {}
            if check.get("code_version") != input_commit({**request, **overrides}):
                raise ValueError(f"{model} code_version differs from the successful input check")
    return record


def verify_selection(record, model, selected):
    if (selected["sample_user_list_sha256"] != record["sample_user_list_sha256"]
            or selected.get("evaluation_counts") != record["checks"][model]["evaluation_counts"]
            or object_sha(selected) != record["checks"][model]["selection_sha256"]):
        raise ValueError(f"{model} selection differs from the successful input check")


def prepare_input_check(request, audit, targets, output):
    """Run the two existing ML preparations in isolation before handing a request to infra."""
    from ml.retraining.recommendation_worker import create_worker, pin
    record = _identity(request)
    verify_attempt(request, audit)
    from ml.retraining.model_inputs import checked_manifest
    purchase = checked_manifest(request["input_manifests"]["conversion_model"])
    if object_sha(purchase["quality_audit"]) != object_sha(audit):
        raise ValueError("Conversion manifest does not contain the actual quality audit")
    record.update(audit_sha256=object_sha(audit), targets_sha256=object_sha(targets))
    if ("input_check" in request or not isinstance(request.get("models"), dict)
            or set(request["models"]) != set(MODELS)):
        raise ValueError("Expected both model settings before issuing the paired input check")
    record["checks"] = {}
    common = {k: v for k, v in request.items() if k not in ENVELOPE and k != "models"}
    with TemporaryDirectory() as tmp:
        configured = create_worker()
        for model, overrides in request["models"].items():
            if not isinstance(overrides, dict) or set(overrides) - {"current_version", "evaluation_period_utc", "code_version"}:
                raise ValueError("Model overrides may not change the common source")
            context = run_inputs({**common, **overrides, "model": model}, audit, targets)
            if model == "conversion_model":
                conversion_window(context["cutoff_utc"], context["evaluation_period_utc"])
            else:
                recommendation_window(context, context["evaluation_period_utc"])
            context["input_mode"] = MODE
            worker = configured.build(model, request["input_manifests"][model], tmp)
            selected = worker.training_input(context)
            counts = selected.get("evaluation_counts")
            _check_counts(model, counts, targets)
            roster = selected["sample_user_list_sha256"]
            if record.setdefault("sample_user_list_sha256", roster) != roster:
                raise ValueError("The model preparations selected different sample users")
            record["checks"][model] = {"status": "pass", "selection_sha256": object_sha(selected),
                                       "evaluation_counts": counts, "code_version": input_commit(context)}
    _identity(request)
    output = scoped_path(output)
    pin(output, record)
    return {"path": str(output), "sha256": digest(output)}


def prepare_cutoff_request(request, sources, s3, bucket, *, targets=None):
    """Build a triggerable common request last. Never publish to Airflow or claim a cutoff."""
    from mlops.quality_publication import load_audit
    from ml.retraining.recommendation_worker import pin
    from ml.retraining.steps import load_targets

    if (not isinstance(request, dict) or ENVELOPE.intersection(request)
            or {"model", "targets", "input_format", "frozen_input", "ml_input_binding"}.intersection(request)
            or request.get("evaluation_mode", "replay") != "replay"
            or not isinstance(request.get("models"), dict) or set(request["models"]) != set(MODELS)
            or not isinstance(sources, dict) or set(sources) != set(MODELS)):
        raise ValueError("Expected a common replay request and both model sources")
    pending = {**request, "input_mode": MODE, "input_manifests": {}}
    per_cutoff(pending)
    targets = load_targets() if targets is None else targets
    # The producer reads the original replay audit before the envelope exists.
    # The DAG consumer must still validate the completed request via load_quality_audit.
    audit = load_audit(s3, bucket, request)
    verify_attempt(request, audit)
    common = {k: v for k, v in request.items() if k != "models"}
    specs = {}
    for model in MODELS:
        source = sources[model]
        overrides = request["models"][model]
        if (not isinstance(source, dict)
                or {"request", "quality_audit", "binding", "evaluation_period_utc",
                    "official_preparation", "frozen_input"}.intersection(source)
                or not isinstance(overrides, dict)
                or set(overrides) - {"current_version", "evaluation_period_utc", "code_version"}):
            raise ValueError("A cutoff source cannot override its run, audit or evaluation period")
        projected = {**common, **overrides, "model": model}
        context = run_inputs(projected, audit, targets)
        validate_publication(model, source.get("publication"), context["current_version"])
        period = context["evaluation_period_utc"]
        if model == "conversion_model":
            conversion_window(context["cutoff_utc"], period)
            match = {"request": projected, "quality_audit": audit}
        else:
            recommendation_window(context, period)
            match = {"binding": _binding(context, (*IDENTITY[1:], "current_version"))}
        specs[model] = {**source, **match, "evaluation_period_utc": period}

    if "performance_input" in request:
        from ml.retraining.performance_start import verify_current_bundle
        verify_current_bundle(request["performance_input"], specs["rec_model"])

    base = scoped_path(os.environ["ML_RETRAINING_OUTPUT_ROOT"]).resolve()
    folder = base / request["run_id"] / "inputs"
    if folder.resolve() != folder:
        raise ValueError("A cutoff may not redirect its output to another run")
    folder.mkdir(parents=True, exist_ok=True)
    for name in (*MODELS, "check", "request"):
        path = folder / (name + ".json")
        if path.resolve() != path:
            raise ValueError("A cutoff cannot reuse a redirected file")
    for model, spec in specs.items():
        path = folder / (model + ".json")
        _check_paths(model, spec, folder)
        pin(path, spec)
        pending["input_manifests"][model] = {"path": str(path), "sha256": digest(path)}
    pending["input_check"] = prepare_input_check(pending, audit, targets, folder / "check.json")
    checked_pair(pending, audit=audit, targets=targets)
    return pin(folder / "request.json", pending)
