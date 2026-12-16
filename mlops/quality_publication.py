"""Bind a completed data09 quality check to its immutable run/snapshot at the producer."""
import json

from ml.conversion_model.models.logistic.bundle_registry import encode, object_bytes
from ml.trial_registry import put_once
from mlops.model_versions import identifier


def checked_versions(value):
    if not isinstance(value, dict) or not value or any(
        not isinstance(k, str) or not k.strip() or type(v) is not int or v < 0
        for k, v in value.items()
    ):
        raise ValueError('Expected a pinned Delta version for each training input')
    return dict(value)


def audit_key(run_id, snapshot_id, attempt):
    if type(attempt) is not int or attempt < 1:
        raise ValueError("A positive quality attempt is required")
    return f"quality/{identifier(run_id)}/{identifier(snapshot_id)}/{attempt}"


def publish_audit(spark, delta_root, s3, bucket, run_id, snapshot_id, case, attempt, result, *, delta_versions):
    """Call with the frozen snapshot's actual evaluate() result, including failures."""
    from quality_gate import AUDIT_SCHEMA

    key = audit_key(run_id, snapshot_id, attempt)
    path = f"{delta_root.rstrip('/')}/{key}"
    status, evaluated, passed, failed, elapsed, memory, errors = result
    values = (case, attempt, status, evaluated, passed, failed, elapsed, memory,
              status != "pass", status == "pass", errors[:600], run_id, snapshot_id)
    values += (checked_versions(delta_versions),)
    schema = AUDIT_SCHEMA + ", run_id string, snapshot_id string, delta_versions map<string,long>"
    frame = spark.createDataFrame([values], schema)
    # The same attempt may be retried after the Delta commit but before S3 publication.
    frame.write.format("delta").mode("append").option("txnAppId", key).option("txnVersion", 1).save(path)
    rows = spark.read.format("delta").option("versionAsOf", 0).load(path).take(2)
    # A restarted scan may measure different duration/RSS. Publish the first
    # committed attempt's measurements, but never accept different outcomes/inputs.
    if len(rows) != 1 or any(rows[0][i] != value for i, value in enumerate(values) if i not in (6, 7)):
        raise ValueError("Quality attempt already contains another result")
    row = rows[0].asDict()
    put_once(s3, bucket, key + ".json", encode(row))
    return row


def load_audit(s3, bucket, request):
    key = audit_key(request["run_id"], request["snapshot_id"], request["audit_attempt"])
    raw, _ = object_bytes(s3, bucket, key + ".json")
    row = json.loads(raw)
    if checked_versions(row.get('delta_versions')) != checked_versions(request.get('delta_versions')):
        raise ValueError('Quality audit Delta tables or versions differ from training input')
    if type(row.get("attempt")) is not int or (row["run_id"], row["snapshot_id"], row["attempt"]) != (
            request["run_id"], request["snapshot_id"], request["audit_attempt"]):
        raise ValueError("Persisted quality audit does not belong to this input")
    return row
