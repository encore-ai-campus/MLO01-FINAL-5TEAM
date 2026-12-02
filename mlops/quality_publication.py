"""Bind a completed data09 quality check to its immutable run/snapshot at the producer."""
import json

from ml.conversion_model.models.logistic.bundle_registry import encode, object_bytes
from ml.trial_registry import put_once
from mlops.model_versions import identifier


def audit_key(run_id, snapshot_id, attempt):
    if type(attempt) is not int or attempt < 1:
        raise ValueError("A positive quality attempt is required")
    return f"quality/{identifier(run_id)}/{identifier(snapshot_id)}/{attempt}"


def publish_audit(spark, delta_root, s3, bucket, run_id, snapshot_id, case, attempt, result, *, delta_version=None):
    """Call with the frozen snapshot's actual evaluate() result, including failures."""
    from quality_gate import AUDIT_SCHEMA

    key = audit_key(run_id, snapshot_id, attempt)
    path = f"{delta_root.rstrip('/')}/{key}"
    status, evaluated, passed, failed, elapsed, memory, errors = result
    values = (case, attempt, status, evaluated, passed, failed, elapsed, memory,
              status != "pass", status == "pass", errors[:600], run_id, snapshot_id)
    schema = AUDIT_SCHEMA + ", run_id string, snapshot_id string"
    if delta_version is not None:
        if type(delta_version) is not int or delta_version < 0:
            raise ValueError('A nonnegative pinned Delta version is required')
        values += (delta_version,)
        schema += ', delta_version long'
    frame = spark.createDataFrame([values], schema)
    # The same attempt may be retried after the Delta commit but before S3 publication.
    frame.write.format("delta").mode("append").option("txnAppId", key).option("txnVersion", 1).save(path)
    rows = spark.read.format("delta").option("versionAsOf", 0).load(path).take(2)
    if len(rows) != 1 or tuple(rows[0]) != values:
        raise ValueError("Quality attempt already contains another result")
    row = rows[0].asDict()
    put_once(s3, bucket, key + ".json", encode(row))
    return row


def load_audit(s3, bucket, request):
    key = audit_key(request["run_id"], request["snapshot_id"], request["audit_attempt"])
    raw, _ = object_bytes(s3, bucket, key + ".json")
    row = json.loads(raw)
    expected = request.get('delta_version')
    versions = request.get('delta_versions', {})
    if expected is None and versions:
        expected = versions.get('behavior_clean', versions.get('action_table'))
        if expected is None and len(versions) == 1:
            expected = next(iter(versions.values()))
        if expected is None:
            raise ValueError('Specify the audited action_table version explicitly')
    if expected is None or type(expected) is not int or expected < 0:
        raise ValueError('Training request requires the audited Delta version')
    if row.get('delta_version') != expected:
        raise ValueError('Quality audit Delta version differs from training input')
    if (row["run_id"], row["snapshot_id"], row["attempt"]) != (
            request["run_id"], request["snapshot_id"], request["audit_attempt"]):
        raise ValueError("Persisted quality audit does not belong to this input")
    return row
