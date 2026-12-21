"""Select the existing quality contract without weakening ordinary Delta replay."""


def official_quality_request(request):
    """Use the explicitly supplied common/model periods without changing the DAG request."""
    from ml.retraining.steps import utc
    common = request.get("evaluation_period_utc")
    models = request.get("models")
    periods = []
    if models is not None:
        if not isinstance(models, dict) or set(models) != {"conversion_model", "rec_model"}:
            raise ValueError("Official common quality requires both model settings")
        for config in models.values():
            if not isinstance(config, dict):
                raise ValueError("Invalid model settings in the common quality request")
            periods.append(config.get("evaluation_period_utc", common))
    if common is not None:
        periods.append(common)
    if not periods:
        raise ValueError("An explicit evaluation period is required for official quality")
    for period in periods:
        if not isinstance(period, (list, tuple)) or len(period) != 2 or any(not isinstance(v, str) for v in period):
            raise ValueError("Both models must supply the official evaluation period")
    first = tuple(map(utc, periods[0]))
    if any(tuple(map(utc, period)) != first for period in periods[1:]):
        raise ValueError("Both models must use the same official evaluation period")
    return {**request, "evaluation_period_utc": list(periods[0])}


def load_quality_audit(s3, bucket, request):
    """Shared quality callback: verified official files or the unchanged S3 audit.

    The infrastructure DAG must call this function explicitly. Importing the ML
    worker does not replace the DAG's existing quality callback or publish audit
    records. A failed official-file gate never falls back to another audit.
    """
    from ml.retraining.cutoff_inputs import checked_pair, per_cutoff, verify_attempt
    paired = per_cutoff(request)
    if paired:
        checked_pair(request)
    if request.get("input_format") is not None:
        from ml.retraining.parquet_quality import FORMAT, gate_audit
        checked = official_quality_request(request) if request["input_format"] == FORMAT else request
        return gate_audit(checked)

    from mlops.quality_publication import load_audit
    audit = load_audit(s3, bucket, request)
    if paired:
        verify_attempt(request, audit)
        checked_pair(request, audit=audit)
    return audit
