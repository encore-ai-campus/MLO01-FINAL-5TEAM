"""Isolated test of the real serving feature gate. Never select a trial via DAG conf."""

from hashlib import sha256
import json
import os
from pathlib import Path


def isolated_run(run_id):
    """Only a dedicated worker process with a matching reserved ID can run this test."""
    from ml.trial_registry import FEATURE_TRIAL_PREFIX, FEATURE_TRIAL_RUN, REGISTRY_NAMES, MODEL_KEYS
    configured = os.environ.get("ML_FEATURE_TRIAL_RUN_ID")
    if configured is None and FEATURE_TRIAL_RUN is None:
        if str(run_id).startswith(FEATURE_TRIAL_PREFIX):
            raise ValueError("Isolated feature trial worker required")
        return False
    expected = {"rec_model": "rec_recommendation_test_279", "conversion_model": "rec_conversion_test_279"}
    prefix = os.environ.get("MODEL_PREFIX", "").strip("/").split("/")
    if (not configured or configured != FEATURE_TRIAL_RUN or configured != run_id
            or REGISTRY_NAMES != expected or MODEL_KEYS != {v: k for k, v in expected.items()}
            or not os.environ.get("MODEL_BUCKET", "").strip()
            or prefix[-1] != run_id or prefix[0] == "trials" or any(p in ("", ".", "..") for p in prefix)
            or any(os.environ.get(f"ML_RECOMMENDATION_{action}_RESUME_{field}")
                   for action in ("REGISTRATION", "EVALUATION") for field in ("SPEC", "SHA256"))):
        raise ValueError("Feature trial run, registry or storage scope differs")
    return True


def check_baseline(context):
    """Check the same read-only current pointer and registry that the common publisher will use."""
    from mlops.model_versions import configured_publisher, feature
    from ml.trial_registry import REGISTRY_NAMES
    name = context["model"]
    publisher = configured_publisher(name)
    pointer = publisher.current()
    if (publisher.registered != REGISTRY_NAMES[name]
            or not context["current_version"] or pointer.get(name + "_version") != context["current_version"]
            or pointer.get("publication", {}).get("intent", {}).get("run_id") == context["run_id"]
            or (name == "rec_model" and feature(pointer, name) != definition()["base"])):
        raise ValueError("Trial baseline does not match the serving model")
    # The shared release step looks up the registry even if offline evaluation rejects a candidate.
    registered = publisher.registry.get_registered_model(publisher.registered)
    if registered.aliases.get("production") is not None or registered.tags.get("isolated_trial") is not None:
        raise ValueError("Expected a dedicated trial registry without a production alias")
    candidate = registered.aliases.get("candidate")
    if candidate is not None:
        version = publisher.registry.get_model_version(publisher.registered, candidate)
        if version.tags.get("trial_id") != context["run_id"]:
            raise ValueError("Trial registry has another run's candidate")


def definition():
    from ml.rec_model.lineage import input_code_receipt
    from reco.core import FEATURES
    spec = {"base": input_code_receipt()["input_code_version"], "features": list(FEATURES),
            "column": "session_views", "transform": "sqrt(view_count)", "dtype": "float32",
            "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}
    encoded = json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()
    return {**spec, "version": sha256(encoded).hexdigest()}


def transformed(query, names):
    """Convert only verified log1p counts. Never mutate a source query or the baseline."""
    import numpy as np
    x = query["features"]
    if (query["feature_names"] != names or len(names) != 18 or x.dtype != np.float32
            or x.shape != (len(query["items"]), len(names)) or not np.isfinite(x).all()):
        raise ValueError("Unexpected trial input contract")
    index = names.index("session_views")
    original = x[:, index]
    with np.errstate(over="raise", invalid="raise"):
        count = np.rint(np.expm1(original.astype(np.float64)))
        if (np.any(original < 0) or not np.array_equal(np.log1p(count).astype(np.float32), original)
                or np.any(np.log1p(count + 1).astype(np.float32) == original)
                or np.any((count > 0) & (np.log1p(np.maximum(count - 1, 0)).astype(np.float32) == original))):
            raise ValueError("Ambiguous or invalid session view count")
    trial = x.copy()
    trial[:, index] = np.sqrt(count)
    return {**query, "features": trial}


def training_arm(rows, names):
    """Bind the transformed input and require a real change in a fitted group."""
    from ml.retraining.recommendation_stages import rankable_event_time, update_query_digest
    output, digest, changed = [], sha256(), 0
    for row in rows:
        candidate = transformed(row, names)
        update_query_digest(digest, candidate)
        if rankable_event_time(row) is not None:
            changed += int((row["features"] != candidate["features"]).any())
        output.append(candidate)
    if not changed:
        raise ValueError("Feature trial did not change any rankable group")
    return output, {"sha256": digest.hexdigest(), "changed_groups": changed}


def verify_registration(context, root, identity, result, publication):
    """Bind the test definition to the fitted ranker before the common service checks."""
    from ml.retraining.evaluation_provenance import input_commit
    from ml.retraining.recommendation_stages import verified_candidate
    spec = definition()
    version, training, _ = verified_candidate(root / "candidate", spec["features"], {
        "run_id": context["run_id"], "code_version": input_commit(context), "feature_trial": spec,
        "current_version": context["current_version"]})
    if (identity != version or result["alias"] != "candidate"
            or result["mlflow_model"] != "rec_recommendation_test_279"
            or publication["feature_version"] != spec["version"]
            or result["settings"]["ranker_version"] != training["ranker_sha256"]
            or result["settings"]["feature_schema_version"] != spec["version"]):
        raise ValueError("Trial registration differs from the fitted model")
