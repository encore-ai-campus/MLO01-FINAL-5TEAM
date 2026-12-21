"""Bind model-owned fixed inputs after validating the unchanged common request."""

from copy import deepcopy
import os
from pathlib import Path

from ml.conversion_model.storage import digest, read_json
from ml.retraining.steps import run_inputs, utc
from ml.retraining.evaluation_provenance import input_commit


BINDING = "ml_input_binding"
RECOMMENDATION_FORMAT = "audited-official-recommendation-v1"


def configured_manifest(model):
    names = (("ML_CONVERSION_RUN_SPEC", "ML_CONVERSION_SPEC_SHA256") if model == "conversion_model"
             else ("ML_RECOMMENDATION_INPUT_MANIFEST", "ML_RECOMMENDATION_INPUT_SHA256"))
    path, checksum = (os.environ.get(name) for name in names)
    if path is None and checksum is None:
        return None
    if not path or not checksum:
        raise ValueError("Both model input manifest path and SHA-256 are required")
    return {"path": str(Path(path).resolve()), "sha256": checksum}


def checked_manifest(ref):
    if (not isinstance(ref, dict) or set(ref) != {"path", "sha256"}
            or not isinstance(ref["path"], str) or not isinstance(ref["sha256"], str)
            or len(ref["sha256"]) != 64 or digest(Path(ref["path"])) != ref["sha256"]):
        raise ValueError("Model input manifest checksum differs")
    return read_json(Path(ref["path"]))


def same_execution(context, source):
    for key in ("run_id", "model", "mode", "sample_version", "current_version"):
        if context.get(key) != source.get(key):
            raise ValueError(f"Model input manifest belongs to another {key}")
    if input_commit(context) != input_commit(source):
        raise ValueError("Model input manifest belongs to another code_version")
    if (utc(context["cutoff_utc"]) != utc(source["cutoff_utc"])
            or tuple(map(utc, context["evaluation_period_utc"]))
            != tuple(map(utc, source["evaluation_period_utc"]))):
        raise ValueError("Model input cutoff or evaluation period differs")


def assemble(common, request, audit, ref, spec):
    if BINDING in request or "frozen_input" in request:
        raise ValueError("The common request must not contain model-owned input bindings")
    if common["model"] == "conversion_model":
        if "frozen_input" not in spec.get("request", {}):
            return common
        expected = run_inputs(spec["request"], spec["quality_audit"], common["targets"])
        same_execution(common, expected)
        for key in ("training_period_utc", "validation_period_utc"):
            period = expected.get(key, spec.get("training", {}).get(key))
            if key in common and (period is None or tuple(map(utc, common[key])) != tuple(map(utc, period))):
                raise ValueError("Model input training or validation period differs")
        added = {"frozen_input": deepcopy(expected["frozen_input"])}
    else:
        from ml.retraining.parquet_quality import FORMAT, gate_audit
        binding = spec.get("binding", {})
        if binding.get("input_format") != FORMAT:
            return common
        if common["mode"] != "demo":
            raise ValueError("Fixed official recommendation input requires demo mode")
        if any(key not in common for key in ("training_period_utc", "validation_period_utc", "evaluation_period_utc")):
            raise ValueError("The common fixed-input request requires all three UTC periods")
        split = utc(spec["validation_start_utc"])
        if (utc(common["training_period_utc"][1]) != split
                or utc(common["validation_period_utc"][0]) != split
                or utc(common["validation_period_utc"][1]) != utc(common["cutoff_utc"])):
            raise ValueError("Common periods differ from the recommendation manifest split")
        source = {**deepcopy(binding), "model": "rec_model", "mode": "demo",
                  "run_id": common["run_id"], "code_version": input_commit(common),
                  "training_period_utc": deepcopy(common["training_period_utc"]),
                  "validation_period_utc": deepcopy(common["validation_period_utc"]),
                  "evaluation_period_utc": deepcopy(spec["evaluation_period_utc"]),
                  "evaluation_mode": "fixed_official", "fixed_input_sha256": ref["sha256"]}
        same_execution(common, source)
        if (common.get("evaluation_mode") not in (None, "fixed_official")
                or common.get("fixed_input_sha256") not in (None, ref["sha256"])):
            raise ValueError("Common recommendation evaluation differs from the pinned manifest")
        source_audit = gate_audit(source)
        # This is a verified local file-input result, never a fabricated S3 audit row.
        added = {"evaluation_mode": "fixed_official", "fixed_input_sha256": ref["sha256"],
                 "frozen_input": {"format": RECOMMENDATION_FORMAT, "request": source,
                                  "quality_audit": source_audit, "manifest": deepcopy(ref)}}
    return {**common, **added, "code_version": input_commit(common),
            BINDING: {"manifest": deepcopy(ref), "common_request": deepcopy(request),
                      "common_audit": deepcopy(audit)}}


def model_run_inputs(request, audit, targets):
    """Do not change the shared snapshot/audit; add only checked model-specific metadata."""
    from ml.retraining.cutoff_inputs import checked_pair, per_cutoff, verify_attempt
    common = run_inputs(request, audit, targets)
    if per_cutoff(request):
        checked_pair(request, audit=audit, targets=targets)
        verify_attempt(request, audit)
        return common
    if "performance_input" in request:
        raise ValueError("Performance-triggered runs require paired cutoff manifests")
    ref = configured_manifest(common["model"])
    if ref is None:
        return common
    bound = assemble(common, request, audit, ref, checked_manifest(ref))
    if bound is common:
        return common
    return run_inputs({k: v for k, v in bound.items() if k != "targets"}, audit, targets)


def verify_model_context(context, *, expected_manifest=None):
    """Rebuild the gate's exact context from its original common request and pinned file."""
    record = context.get(BINDING)
    if (not isinstance(record, dict) or set(record) != {"manifest", "common_request", "common_audit"}
            or (expected_manifest is not None and record["manifest"] != expected_manifest)):
        raise ValueError("Invalid model input binding")
    common = run_inputs(record["common_request"], record["common_audit"], context["targets"])
    expected = assemble(common, record["common_request"], record["common_audit"],
                        record["manifest"], checked_manifest(record["manifest"]))
    if expected != context:
        raise ValueError("Model context differs from its verified common request or manifest")
    return record
