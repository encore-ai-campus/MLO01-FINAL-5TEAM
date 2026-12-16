"""Bind a rehearsal to separately audited, immutable official model inputs."""

from pathlib import Path

from ml.conversion_model.storage import digest, read_json


def input_binding(context):
    """Keep actual file hashes distinct from genuine Delta table versions."""
    binding = {'snapshot_id': context['snapshot_id']}
    if context.get('input_format') is not None:
        from ml.retraining.parquet_quality import FORMAT
        if context['input_format'] != FORMAT:
            raise ValueError('Unknown frozen source format')
        binding.update(input_format=FORMAT, source_files=context['source_files'],
                       quality_receipt=context['quality_receipt'])
    else:
        binding['delta_versions'] = context['delta_versions']
    return binding


def source_context(context):
    """Keep rehearsal identity separate; never relabel historical observations."""
    from ml.retraining.steps import run_inputs, utc
    from ml.retraining.evaluation_provenance import input_commit

    if "frozen_input" not in context:
        return context
    frozen = context["frozen_input"]
    recommendation = (context.get("model") == "rec_model" and isinstance(frozen, dict)
                      and frozen.get("format") == "audited-official-recommendation-v1")
    fields = ({"format", "request", "quality_audit", "manifest"} if recommendation else
              {"format", "request", "quality_audit", "official_manifest", "current_training"})
    if (context.get("mode") != "demo" or not isinstance(frozen, dict) or set(frozen) != fields
            or (not recommendation and (context.get("model") != "conversion_model"
                                        or frozen["format"] != "audited-official-purchase-v1"))):
        raise ValueError("Expected an explicit demo official model input contract")
    request = frozen["request"]
    if not isinstance(request, dict) or "frozen_input" in request:
        raise ValueError("Nested frozen input is not allowed")
    source = run_inputs(request, frozen["quality_audit"], context["targets"])
    for key in ("model", "mode", "sample_version", "current_version"):
        if source.get(key) != context.get(key):
            raise ValueError(f"Frozen source differs from the rehearsal {key}")
    if input_commit(source) != input_commit(context):
        raise ValueError("Frozen source differs from the rehearsal code_version")
    if (utc(source["cutoff_utc"]) != utc(context["cutoff_utc"])
            or list(map(utc, source["evaluation_period_utc"]))
            != list(map(utc, context["evaluation_period_utc"]))):
        raise ValueError("Frozen source differs from the rehearsal cutoff or evaluation period")
    if not recommendation and not source.get("replay_run_id"):
        raise ValueError("Frozen source requires its original truth replay_run_id")
    if recommendation:
        from ml.retraining.model_inputs import checked_manifest
        spec = checked_manifest(frozen["manifest"])
        from ml.retraining.parquet_quality import FORMAT
        binding = spec.get("binding", {})
        keys = ("snapshot_id", "input_format", "source_files", "quality_receipt",
                "sample_version", "cutoff_utc", "current_version")
        if (source.get("input_format") != FORMAT or source.get("evaluation_mode") != "fixed_official"
                or source.get("fixed_input_sha256") != frozen["manifest"]["sha256"]
                or any(binding.get(key) != source.get(key) for key in keys)
                or tuple(map(utc, spec["evaluation_period_utc"]))
                != tuple(map(utc, source["evaluation_period_utc"]))):
            raise ValueError("Frozen recommendation source differs from its pinned manifest")
        for key in ("training_period_utc", "validation_period_utc"):
            if key in context and tuple(map(utc, context[key])) != tuple(map(utc, source[key])):
                raise ValueError("Frozen recommendation periods differ from the common request")
        return source
    artifact = frozen["official_manifest"]
    if (not isinstance(artifact, dict) or set(artifact) != {"path", "sha256"}
            or not isinstance(artifact["path"], str) or not artifact["path"]
            or not isinstance(artifact["sha256"], str) or len(artifact["sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in artifact["sha256"])):
        raise ValueError("Expected the official release manifest path and SHA-256")
    if source.get('input_format') is not None:
        from ml.retraining.parquet_quality import verify_receipt
        receipt = verify_receipt(source['quality_receipt'], source['source_files'])
        if receipt['official_release']['sha256'] != artifact['sha256']:
            raise ValueError('Frozen official release differs from its Parquet quality receipt')
        for key in ('training_period_utc', 'validation_period_utc'):
            if key in context and tuple(map(utc, source[key])) != tuple(map(utc, context[key])):
                raise ValueError('Frozen source differs from the rehearsal ' + key)
    return source


def bind_selection(context, actual):
    """Record both identities; the outer IDs describe orchestration, not source rows."""
    source = source_context(context)
    if source is context:
        return actual
    identity = {'replay_run_id', 'snapshot_id', 'delta_versions', 'input_format', 'source_files', 'quality_receipt'}
    evidence = {k: v for k, v in actual.items() if k not in identity}
    evidence.update(**input_binding(context), frozen_source=actual)
    if "replay_run_id" in context:
        evidence["replay_run_id"] = context["replay_run_id"]
    return evidence


def verify_selection(context, evidence):
    from ml.retraining.steps import validate_training_input

    if "ml_input_binding" in context:
        from ml.retraining.model_inputs import verify_model_context
        verify_model_context(context)
    source = source_context(context)
    if source is context:
        if "frozen_source" in evidence:
            raise ValueError("Unrequested frozen source selection")
        return
    actual = evidence.get("frozen_source")
    if not isinstance(actual, dict) or "frozen_source" in actual:
        raise ValueError("Missing frozen source selection")
    validate_training_input(source, actual)
    for key in ("sample_bps", "sample_version", "last_training_event_utc", "last_label_confirmed_at_utc"):
        if evidence.get(key) != actual.get(key):
            raise ValueError(f"Frozen selection differs from the actual source {key}")
    if context["model"] == "rec_model":
        checksum = context["frozen_input"]["manifest"]["sha256"]
        if actual.get("input_manifest_sha256") != checksum or actual.get("relation_data_version") != checksum:
            raise ValueError("Frozen selection lacks the pinned recommendation manifest")
    elif actual.get("official_manifest_sha256") != context["frozen_input"]["official_manifest"]["sha256"]:
        raise ValueError("Frozen selection lacks the pinned official release identity")


def verify_official_sample(context, samples):
    """Read the supplied official roster; do not sample users or manufacture an audit."""
    from ml.conversion_model.data_prep.team_data import load_samples
    import pyarrow.parquet as pq

    source_context(context)
    artifact = context["frozen_input"]["official_manifest"]
    path = Path(artifact["path"])
    if digest(path) != artifact["sha256"]:
        raise ValueError("Official release manifest checksum differs")
    release = read_json(path)
    if release.get("complete") is not True or type(release.get("modulus")) is not int or release["modulus"] != 50:
        raise ValueError("Expected the complete official common 2% release")
    roster = release["user_file"]
    name = roster["file"]
    if not isinstance(name, str) or Path(name).name != name or name in (".", ".."):
        raise ValueError("Official roster must be a sibling filename")
    users_path = path.parent / name
    if digest(users_path) != roster["sha256"]:
        raise ValueError("Official user roster checksum differs")
    users = pq.read_table(users_path, columns=["user_id"]).column(0).to_pylist()
    sample = load_samples(samples)[200]
    if (None in users or len(set(map(str, users))) != len(users)
            or type(release.get("sample_users")) is not int or len(users) != release["sample_users"]
            or frozenset(map(str, users)) != sample.users or sample.version != context["sample_version"]):
        raise ValueError("Training roster differs from the supplied official 2% users")
    provenance = read_json(samples).get("source_bundle", {})
    if (provenance.get("manifest_sha256") != artifact["sha256"]
            or provenance.get("user_file_sha256") != roster["sha256"]):
        raise ValueError("Sample manifest is not linked to the official release")
    return {"official_manifest_sha256": artifact["sha256"], "official_users_sha256": roster["sha256"]}


def verify_current_training(context, fixed):
    """The current model's fit and selection records must precede evaluation."""
    from ml.retraining.steps import utc

    record = context["frozen_input"]["current_training"]
    if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
        raise ValueError("Expected the current model training receipt and SHA-256")
    path = Path(record["path"])
    if digest(path) != record["sha256"]:
        raise ValueError("Current model training receipt checksum differs")
    receipt = read_json(path)
    model_hash = digest(Path(fixed["current"]["model"]))
    model = receipt.get("models", {}).get("logistic", {})
    declared = receipt.get("files_sha256", {}).get("logistic.json", model.get("sha256"))
    if declared != model_hash:
        raise ValueError("Current training receipt describes another model")
    config = receipt.get("config", receipt)
    for key in ("training_period_utc", "validation_period_utc"):
        start, end = map(utc, config[key])
        if not start < end <= utc(context["evaluation_period_utc"][0]):
            raise ValueError("Evaluation overlaps current model fitting or selection")
    return record["sha256"]
