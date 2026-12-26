"""Prepare a previously fitted feature trial and inspect a registration. No registry writes."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Callable, NamedTuple

from ml import trial_registry
from ml.retraining import feature_trial, saved_evaluation, steps
from ml.retraining.evaluation_provenance import saved_input_scope
from ml.retraining.frozen_input import source_context
from ml.retraining.ranking_selection import selection_artifacts
from ml.retraining.recommendation_stages import file_sha, verified_candidate
from ml.retraining.recommendation_worker import RecommendationWorker, pin, registration_evidence
from ml.retraining.service_validation import CheckedRecommendationInputs
from ml.trial_registry import check_relation_cutoff, encode, recommendation_contract, tags_for, training_files


MODEL = "rec_model"
REGISTRY = "rec_recommendation_test_279"
EXPECTED = {"stage": "input_definition", "reason": "feature_definition_mismatch", "status": "defer"}
ROOT = Path(__file__).resolve().parents[2]


class TrialSource(NamedTuple):
    root: Path
    review: bytes
    expected_sha256: str


class TrialExecution(NamedTuple):
    execution_id: str
    code_receipt: dict


class ServiceChecks(NamedTuple):
    inputs: CheckedRecommendationInputs
    snapshot: Callable[[], dict]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return sha256(data).hexdigest()


def original(root, review, expected_sha256):
    require(sha(review) == expected_sha256, "Changed review")
    plan = json.loads(review)
    run = plan["source_run"]
    require(plan["test_only"] is True and plan["allow_switch"] is False
            and plan["actual_registration"] is False and plan["original_decision"] == "keep"
            and plan["required_result"] == EXPECTED and plan["trial_model"] == REGISTRY
            and feature_trial.isolated_run(run) and trial_registry.REGISTRY_NAMES[MODEL] == REGISTRY
            and os.environ["MODEL_PREFIX"] == "models/" + run
            and os.environ["MODEL_BUCKET"] == "team5-ml-trial-279", "Expected isolated review")
    require(root.resolve(strict=True) == root and root.name == MODEL and root.parent.name == run,
            "Wrong source directory")
    required = {"request.json", "publication.json", "comparison.json", "candidate-id.json",
                "candidate/training.json", "candidate/ranker.txt", "selection.json",
                "relation.json", "relation-source.json", "relations/result.json"}
    require(set(plan["training_files"]) == required, "Incomplete review")
    for key, digest in plan["training_files"].items():
        path = root / key
        require(path.resolve(strict=True) == path and path.is_file() and file_sha(path) == digest,
                f"Changed original {key}")
    return plan


def _execution_code(ref):
    receipt = saved_evaluation.load(ref)
    return saved_evaluation.verified_execution_code(
        {"evaluation_code_receipt": ref, "evaluation_sources": receipt["files_sha256"]}, ROOT)


def _baseline(plan, actual):
    expected = plan["baseline_history"]
    require(isinstance(expected, dict) and set(expected) == {"conversion_model", MODEL}
            and expected == actual, "API baseline differs")
    for model, metadata in expected.items():
        require(isinstance(metadata, dict) and isinstance(metadata.get(model + "_version"), str)
                and metadata[model + "_version"].strip()
                and re.fullmatch("[0-9a-f]{64}", metadata.get("bundle_sha256", "")),
                "Invalid API baseline")


def _dependencies(plan):
    # Imported registry and publisher code is outside the standard evaluation receipt.
    for key in ("ml/trial_registry.py", "mlops/model_versions.py"):
        require(file_sha(ROOT / key) == plan["code_pins"][key], "Registry or publisher source changed")


def _check_bindings(plan, context, checks):
    inputs = checks.inputs
    require(isinstance(inputs, CheckedRecommendationInputs), "Missing checked inputs")
    manifest = context["ml_input_binding"]["manifest"]
    pins = plan["original_inputs"]
    require(manifest["sha256"] == inputs.source.checksum == pins["recommendation.review.json"]
            and Path(manifest["path"]).resolve() == inputs.source.path, "Wrong recommendation manifest")
    for field, name in (("probe_inputs", "rec_model-inputs.json"), ("online_evidence", "rec_model-runtime.json")):
        require(inputs.validation.settings[field]["sha256"] == pins["evidence/" + name],
                "Wrong service input")
    require(inputs.source.spec["service_validation"] == inputs.validation.settings,
            "Service settings differ from the input manifest")
    inputs.source.bound(context)
    inputs.source.verify_inputs(context)
    inputs.validation.recommendation_request(context)


@contextmanager
def _verified(source, execution, checks):
    """Restrict historical reads to the original context inside a separately verified worker."""
    plan = original(*source)
    context = json.loads((source.root / "request.json").read_bytes())
    require(isinstance(execution.execution_id, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,249}", execution.execution_id)
            and execution.execution_id != plan["source_run"],
            "A distinct trial execution ID is required")
    require(context["code_version"] == plan["source_commit"] and context["run_id"] == plan["source_run"]
            and context["model"] == MODEL, "Wrong original training context")
    _dependencies(plan)
    commit = _execution_code(execution.code_receipt)
    provenance = {"execution_id": execution.execution_id, "training_commit": context["code_version"],
                  "inspection_commit": commit, "code_receipt_sha256": execution.code_receipt["sha256"]}
    with saved_input_scope(context, commit):
        _check_bindings(plan, context, checks)
        try:
            yield provenance
        finally:
            original(*source)
            _dependencies(plan)
            require(_execution_code(execution.code_receipt) == commit, "Inspection code changed")


def _prepare(source, scratch, provenance):
    """Build the registration inputs in a fresh scratch folder. Never invoke register_trial."""
    root, review, expected_sha256 = source
    plan = original(root, review, expected_sha256)
    require(scratch.resolve(strict=True) == scratch and not scratch.is_relative_to(root.parent)
            and not any(scratch.iterdir()), "Expected separate empty scratch")
    context, report, relation, pub, ids = [
        json.loads((root / (name + ".json")).read_bytes())
        for name in ("request", "comparison", "relation", "publication", "candidate-id")]
    version = plan["deploy_version"]
    require(context["run_id"] == report["run_id"] == plan["source_run"] and context["model"] == MODEL
            and context["current_version"] == report["current_version"] == plan["baseline_history"][MODEL]["rec_model_version"]
            and report["candidate_version"] == pub["deploy_version"] == version != context["current_version"]
            and context["evaluation_period_utc"] == report["evaluation_period_utc"]
            and context["code_version"] == plan["source_commit"] and context["targets"] == steps.load_targets()
            and steps.recommendation_decision(report, context["targets"]) == "keep", "Original decision differs")
    steps.recommendation_window(context, report["evaluation_period_utc"])
    features, policy_type = recommendation_contract()
    definition = feature_trial.definition()
    require(pub["feature_version"] == definition["version"] != definition["base"]
            and all(relation[k] == v for k, v in plan["relation"].items()), "Trial inputs differ")
    identity, fitted, _ = verified_candidate(root / "candidate", features, {
        "feature_trial": definition, "code_version": context["code_version"], "run_id": context["run_id"],
        "current_version": context["current_version"], "retriever_version": relation["retriever_version"],
        "ranker_sha256": plan["training_files"]["candidate/ranker.txt"]})
    require(identity == plan["training_candidate_id"] == report["training_candidate_id"]
            and ids == {"deploy_version": version, "training_candidate_id": identity}, "Different candidate")
    evidence = registration_evidence(root, context, identity, fitted, relation, persist=False)
    source = source_context(context)
    receipt = dict(deploy_version=version, feature_version=definition["version"], feature_trial=definition,
                   test_only=True, original_decision="keep", review_sha256=expected_sha256,
                   source_run=context["run_id"], trial_review=provenance,
                   dataset_version=source["snapshot_id"], sample_version=context["sample_version"],
                   train_cutoff_at=evidence["bundle_last_input_time_utc"], code_version=fitted["code_version"],
                   input_tables=source["source_files"], input_format=source["input_format"],
                   quality_receipt=source["quality_receipt"], model_sha256=fitted["ranker_sha256"],
                   metrics={m + "_delta": report["bundle"][m]["comparison"]["mean_delta"]
                            for m in ("candidate_recall", "recall", "ndcg")})
    tags_for(MODEL, receipt)
    check_relation_cutoff(relation, receipt)
    ranker = (root / "candidate/ranker.txt").read_bytes()
    policy = (json.dumps(pub["policy"], ensure_ascii=False, indent=2) + "\n").encode()
    model = dict(features=features, price_policy=policy_type, input_code_version=definition["version"],
                 training_input=dict(team_sample={"version": receipt["sample_version"]}, registration_evidence=evidence),
                 checksums={"ranker.txt": sha(ranker), "policy.json": sha(policy)})
    selections = selection_artifacts({**context, "candidate_version": version}, report, ranker, policy,
                                     relation["retriever_version"])
    folder = scratch / "registration"
    folder.mkdir()
    for key, data in {"ranker.txt": ranker, "policy.json": policy, **selections}.items():
        with (folder / key).open("xb") as stream:
            stream.write(data)
    pin(folder / "price-model.json", model)
    pin(folder / "receipt.json", receipt)
    files, settings = training_files(MODEL, folder, receipt, relation)
    manifest = {"checksums": {k: sha(v) for k, v in files.items()}, "settings": settings, "relation": relation}
    original(root, review, expected_sha256)
    return {"test_only": True, "source_run": context["run_id"], "original_decision": "keep",
            "trial_review": provenance,
            "mlflow_model": REGISTRY, "rec_model_version": version, "bundle_sha256": sha(encode(manifest)),
            "model_sha256": sha(ranker), "settings": settings, "review_sha256": expected_sha256,
            "receipt_sha256": sha(encode(receipt)), "file_hashes": manifest["checksums"]}


def _stage(root, stage, hashes):
    for key, digest in hashes.items():
        if key == "request.json":
            continue
        target = stage / key
        target.parent.mkdir(exist_ok=True)
        with target.open("xb") as stream:
            stream.write((root / key).read_bytes())
        require(file_sha(target) == digest, "Staging copy differs")


def _inspect(source, registration, registry, checks, evidence):
    """Read a separately completed trial registration. A successful return is always a deferral."""
    root, review, expected_sha256 = source
    inputs, snapshot = checks
    before, provenance = evidence
    plan = original(root, review, expected_sha256)
    run = plan["source_run"]
    _baseline(plan, before)
    _baseline(plan, snapshot())
    require(isinstance(inputs, CheckedRecommendationInputs), "Missing checked inputs")
    require(registration.get("production_before", False) is None
            and registration.get("production_after", False) is None
            and registration["alias"] == "candidate" and registration["mlflow_model"] == REGISTRY,
            "Unexpected alias or registry")
    model = registry.get_registered_model(REGISTRY)
    number = registration["mlflow_version"]
    require(isinstance(number, str) and number.isdecimal() and int(number) > 0
            and model.aliases == {"candidate": number} and "isolated_trial" not in model.tags,
            "Unexpected trial registration")
    item = registry.get_model_version(REGISTRY, number)
    require(item.tags.get("trial_id") == run and item.tags.get("registration_mode") == "shared_trial"
            and item.tags.get("deploy_version") == plan["deploy_version"] and item.status == "READY"
            and item.run_id == registration["run_id"], "Different registered version")
    with TemporaryDirectory() as temp:
        scratch = Path(temp).resolve()
        expected = _prepare(source, scratch, provenance)
        version = plan["deploy_version"]
        recorded = registry.get_run(item.run_id)
        require(recorded.info.status == "FINISHED" and recorded.info.lifecycle_stage == "active"
                and recorded.data.tags.get("trial_id") == run
                and recorded.data.tags.get("bundle_sha256") == expected["bundle_sha256"]
                and recorded.data.tags.get("receipt_sha256") == expected["receipt_sha256"],
                "Trial registration history differs")
        require(all(expected[k] == registration[k] for k in ("settings", "bundle_sha256", "rec_model_version"))
                and registration["bundle_key"] == f"trials/{run}/rec_model/bundles/{version}/manifest.json",
                "Registered bundle differs")
        context = json.loads((root / "request.json").read_bytes())
        worker = RecommendationWorker(inputs, scratch)
        stage = worker.directory(context)
        _stage(root, stage, plan["training_files"])
        pin(stage / "registration-result.json", registration)
        inputs.validation.last_result = None
        try:
            passed = worker.serving_validation_passed(context, version)
        finally:
            after = snapshot()
            require(before == after == plan["baseline_history"], "Changed API metadata")
        result = inputs.validation.last_result
        require(passed is False and isinstance(result, dict)
                and all(result.get(k) == v for k, v in {**EXPECTED, "run_id": run, "model": MODEL,
                        "candidate_version": version, "bundle_sha256": expected["bundle_sha256"]}.items()),
                "Did not observe the required deferral")
    original(root, review, expected_sha256)
    require(registry.get_registered_model(REGISTRY).aliases == {"candidate": number},
            "Alias changed during the check")
    return {"test_only": True, "original_decision": "keep", "service_check": result,
            "trial_review": provenance, "mlflow_version": number,
            "api_before": before, "api_after": after, "review_sha256": expected_sha256}


def registration_arguments(source, execution, scratch, checks):
    """Bind read-only ML inputs to the existing shared trial contract. No client or callback to write."""
    root, review, expected_sha256 = source
    plan = original(root, review, expected_sha256)
    with _verified(source, execution, checks) as provenance:
        before = checks.snapshot()
        _baseline(plan, before)
        preview = _prepare(source, scratch, provenance)
    folder = scratch / "registration"
    receipt = json.loads((folder / "receipt.json").read_bytes())
    require(sha(encode(receipt)) == preview["receipt_sha256"], "Receipt changed")
    relation = json.loads((root / "relation.json").read_bytes())
    original(root, review, expected_sha256)
    return preview, before, dict(trial_id=plan["source_run"], name=MODEL, shared=True,
                                 folder=folder, receipt=receipt, relation=relation)


def inspect_registered(source, execution, registration, checks, before):
    """Consume the existing service adapter's registry and verify a separately registered trial."""
    with _verified(source, execution, checks) as provenance:
        publisher = checks.inputs.validation.publisher({"model": MODEL})
        require(publisher.registered == REGISTRY and publisher.bucket == os.environ["MODEL_BUCKET"]
                and publisher.root == os.environ["MODEL_PREFIX"] + "/" + MODEL, "Unexpected publisher")
        return _inspect(source, registration, publisher.registry, checks, (before, provenance))
