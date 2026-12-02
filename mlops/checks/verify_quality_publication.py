"""Generate passing and failing data09 audit rows from actual Soda checks on small event tables."""
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

FIXTURE_INPUT_KEY = "checks/188/inputs/{case}.json"


def load_fixture_input(s3, bucket, case):
    """Read the input pinned before the audit, independently of the audit outcome."""
    from ml.conversion_model.models.logistic.bundle_registry import object_bytes

    payload, _ = object_bytes(s3, bucket, FIXTURE_INPUT_KEY.format(case=case))
    return json.loads(payload)


def main():
    import boto3
    from delta.tables import DeltaTable
    from pyspark.sql import SparkSession
    from soda_sparkdf import SparkDataFrameDataSource
    from quality_gate import evaluate, required_checks
    from ml.conversion_model.models.logistic.bundle_registry import encode
    from ml.trial_registry import put_once
    from mlops.quality_publication import publish_audit

    contract = Path(__file__).resolve().parents[2] / "data-pipeline/data09/events_contract.yaml"
    required = required_checks(contract.read_text())
    s3 = boto3.client("s3")
    bucket = os.environ["MODEL_BUCKET"]
    with TemporaryDirectory() as directory:
        spark = (SparkSession.builder.master("local[2]").appName("quality-publisher-check")
                 .config("spark.sql.warehouse.dir", directory + "/warehouse")
                 .config("spark.sql.shuffle.partitions", "2")
                 .config("spark.databricks.delta.snapshotPartitions", "2")
                 .config("spark.ui.enabled", "false")
                 .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
                 .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
                 .getOrCreate())
        try:
            source = SparkDataFrameDataSource.from_existing_session(session=spark, name="local_spark")
            row = ("replay:1", datetime(2019, 11, 1), "view", "replay", 1, 1, 10)
            next_row = ("replay:2", datetime(2019, 11, 1, 0, 1), "cart", "replay", 2, 1, 10)
            schema = "event_id string,event_time timestamp,event_type string,source string,event_seq long,user_id long,product_id long"
            cases = (("good", [row], "pass"), ("duplicate", [row, row], "violation"),
                     ("good-again", [row, next_row], "pass"))
            table_path = str(Path(directory) / "silver_behavior")
            for case, rows, status in cases:
                spark.createDataFrame(rows, schema).write.format("delta").mode("overwrite").save(table_path)
                history = DeltaTable.forPath(spark, table_path).history(1)
                version = history.select("version").first()["version"]
                fixture = {
                    "run_id": "qa-" + case,
                    "snapshot_id": "snapshot-" + case,
                    "audit_attempt": 1,
                    "delta_versions": {"silver_behavior": version},
                }
                put_once(s3, bucket, FIXTURE_INPUT_KEY.format(case=case), encode(fixture))
                pinned = spark.read.format("delta").option("versionAsOf", version).load(table_path)
                # The existing Soda contract scans the named events_good table.
                pinned.write.mode("overwrite").saveAsTable("events_good")
                result = evaluate(source, contract, required)
                assert result[0] == status, result
                record = publish_audit(
                    spark, directory, s3, bucket, fixture["run_id"], fixture["snapshot_id"],
                    case, fixture["audit_attempt"], result, delta_versions=fixture["delta_versions"],
                )
                print("AUDIT", record, flush=True)
        finally:
            spark.stop()


if __name__ == "__main__":
    main()
