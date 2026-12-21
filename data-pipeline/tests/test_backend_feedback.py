import json
import sys
import tempfile
import unittest
from pathlib import Path
from importlib.util import find_spec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "data06"))


@unittest.skipUnless(find_spec("pyspark") and find_spec("delta"), "Spark and Delta required")
class BackendFeedback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pyspark.sql import SparkSession
        cls.spark = (SparkSession.builder.master("local[2]").appName("backend-contract")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.ui.enabled", "false")
                     .config("spark.sql.shuffle.partitions", "2")
                     .config("spark.databricks.delta.snapshotPartitions", "1")
                     .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
                     .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def test_replay_predictions(self):
        from feedback import write_feedback
        from feedback_storage import feedback_table
        from unittest.mock import patch
        def frame(*records):
            return self.spark.createDataFrame([(0, i, json.dumps(d)) for i, d in enumerate(records)],
                                              "partition int, offset long, value string")
        time = "2019-11-01T01:02:03Z"
        v2 = dict(schema_version="2", source="replay", replay_run_id="nov-1",
                  event_id="nov.csv.gz:1", session_id="nov.csv.gz:0", raw_session_id=None,
                  log_type="prediction", log_id="p2", prediction_id="p2", request_id=None,
                  occurred_at=time, replay_clock_at=time, produced_at=time)
        v1 = dict(v2, schema_version="1", log_id="p1", prediction_id="p1",
                  event_time_utc=time, replay_time_utc=time, produced_at_utc=time)
        for k in ("occurred_at", "replay_clock_at", "produced_at"):
            del v1[k]
        web = dict(v2, source="web", raw_session_id="browser", replay_run_id=None,
                   log_id="pw", prediction_id="pw")
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict("os.environ", {"DATA06_FEEDBACK_TABLE_NAME": "bronze_feedback",
                                           "DATA06_FEEDBACK_DELTA_URI": ""}):
                target = str(feedback_table(Path(folder) / "test", "feedback_raw"))
                self.assertEqual(Path(target).name, "bronze_feedback")
            mixed = frame(v1, v2, v2, web)
            write_feedback(mixed, target)
            write_feedback(mixed, target)
            for change in [dict(source="web"), dict(source="loadtest"), dict(log_type="click"),
                           dict(log_type="impression"), dict(replay_run_id=None),
                           dict(replay_run_id="no_replay"), dict(event_id=" "),
                           dict(session_id=None), dict(raw_session_id=" "), dict(request_id="wrong")]:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    write_feedback(frame(web, dict(v2, **change)), target)
            actual = self.spark.read.format("delta").load(target).select("log_id").collect()
            self.assertCountEqual([r.log_id for r in actual], ["p1", "p2", "pw"])
            restored = self.spark.read.format("delta").load(target)
            self.assertCountEqual(
                [(r.log_id, r.schema_version, r.raw_session_id) for r in
                 restored.select("log_id", "schema_version", "raw_session_id").collect()],
                [("p1", "1", None), ("p2", "2", None), ("pw", "2", "browser")])

    def test_withdrawal_in_actual_feedback_tables(self):
        for table in ("feedback_raw", "bronze_feedback"):
            with self.subTest(table=table):
                self._check_withdrawal(table)

    def _check_withdrawal(self, table_name):
        from types import SimpleNamespace
        from unittest.mock import patch
        import feedback
        from feedback_storage import feedback_table
        from web_analysis import purge_confirmed_withdrawals

        spark = self.spark
        at = "2019-11-01T00:00:01Z"
        excluded = spark.createDataFrame([("web-5",)], "event_user_id string")
        args = SimpleNamespace(topic="test", fail_after_delta=False)

        def ingest_batch(root, *records):
            batch = spark.createDataFrame(
                [(0, i, 1, row["log_id"], json.dumps(row)) for i, row in enumerate(records)],
                "partition int, offset long, broker_ms long, key string, value string")
            with patch.object(feedback, "selected_checkpoint", return_value="unused"), \
                    patch.object(feedback, "kafka_stream", return_value=batch), \
                    patch.object(feedback, "run_query", side_effect=lambda frame, cp, fn, a: fn(frame, 0)):
                feedback.ingest(spark, args, root)

        with tempfile.TemporaryDirectory() as folder, patch.dict(
                "os.environ", {"DATA06_FEEDBACK_DELTA_URI": "", "DATA06_FEEDBACK_TABLE_NAME": table_name}):
            root = Path(folder) / "test"
            raw, logs = (str(feedback_table(root, n)) for n in ("feedback_raw", "logs"))
            self.assertEqual(Path(raw).name, table_name)
            read = lambda table: spark.read.format("delta").load(table)
            modern = dict(schema_version="2", source="web", user_id="web-5", log_type="impression",
                          log_id="web", raw_session_id="browser", occurred_at=at,
                          replay_clock_at=at, produced_at=at)
            ingest_batch(root, modern, dict(modern, log_id="other", user_id="web-7"),
                         dict(modern, source="replay", replay_run_id="test", log_id="replay"))
            self.assertFalse(Path(logs).exists())
            self.assertEqual(read(raw).count(), 3)
            legacy = dict(source="replay", replay_run_id="test", log_type="impression",
                          user_id="web-5", log_id="old", request_id="req", session_id="session",
                          model_version="v1", feature_revision="1", event_time=at, replay_time=at,
                          feature_as_of=at, product_id=1, position=1)
            with self.assertRaisesRegex(ValueError, "Invalid feedback"):
                ingest_batch(root, dict(legacy, source="web"))
            ingest_batch(root, legacy)
            self.assertEqual([r.source for r in read(logs).select("source").collect()], ["replay"])
            # A pre-existing web row is a defensive fixture, not an accepted legacy message.
            from pyspark.sql import functions as F
            read(logs).withColumn("source", F.lit("web")).withColumn("log_id", F.lit("historic")).write.format(
                "delta").mode("append").save(logs)
            for table, expected in [(raw, ["other", "replay", "old"]), (logs, ["old"])]:
                for _ in range(2):
                    purge_confirmed_withdrawals(spark, table, ["web-5"], excluded)
                self.assertCountEqual([r.log_id for r in read(table).select("log_id").collect()], expected)
            if table_name == "feedback_raw":
                with self.assertRaisesRegex(ValueError, "Unsupported target"):
                    purge_confirmed_withdrawals(spark, str(root / "bronze_feedback"), ["web-5"], excluded)
            with self.assertRaisesRegex(ValueError, "Unsupported target"):
                purge_confirmed_withdrawals(spark, str(root / "unrelated"), ["web-5"], excluded)


if __name__ == "__main__":
    unittest.main()
