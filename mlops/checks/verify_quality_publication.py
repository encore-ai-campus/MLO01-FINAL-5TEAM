"""Generate passing and failing data09 audit rows from actual Soda checks on small event tables."""
from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import boto3
from pyspark.sql import SparkSession
from soda_sparkdf import SparkDataFrameDataSource
from quality_gate import evaluate, required_checks
from mlops.quality_publication import publish_audit


def main():
    contract = Path(__file__).resolve().parents[2] / "data-pipeline/data09/events_contract.yaml"
    required = required_checks(contract.read_text())
    with TemporaryDirectory() as directory:
        spark = (SparkSession.builder.master("local[2]").appName("quality-publisher-check")
                 .config("spark.sql.warehouse.dir", directory + "/warehouse")
                 .config("spark.sql.shuffle.partitions", "2")
                 .config("spark.ui.enabled", "false")
                 .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
                 .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
                 .getOrCreate())
        try:
            source = SparkDataFrameDataSource.from_existing_session(session=spark, name="local_spark")
            row = ("replay:1", datetime(2019, 11, 1), "view", "replay", 1, 1, 10)
            schema = "event_id string,event_time timestamp,event_type string,source string,event_seq long,user_id long,product_id long"
            for case, rows, status in (("good", [row], "pass"), ("duplicate", [row, row], "violation"), ("good-again", [row], "pass")):
                spark.createDataFrame(rows, schema).write.mode("overwrite").saveAsTable("events_good")
                result = evaluate(source, contract, required)
                assert result[0] == status, result
                record = publish_audit(spark, directory, boto3.client("s3"), os.environ["MODEL_BUCKET"],
                                       "qa-" + case, "snapshot-" + case, case, 1, result,
                                       delta_versions={'silver_behavior': 0})
                print("AUDIT", record, flush=True)
        finally:
            spark.stop()


if __name__ == "__main__":
    main()
