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
            target = str(Path(folder) / "feedback")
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


if __name__ == "__main__":
    unittest.main()
