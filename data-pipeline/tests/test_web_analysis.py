import os
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from web_analysis import rebuild, purge_confirmed_withdrawals


@unittest.skipUnless(find_spec('pyspark') and find_spec('delta'), 'Spark and Delta required')
class WebAnalysis(unittest.TestCase):
    def test_web_only(self):
        from pyspark.sql import SparkSession
        spark = (SparkSession.builder.master("local[2]").appName("web-analysis")
                 .config("spark.ui.enabled", "false")
                 .config("spark.sql.shuffle.partitions", "2")
                 .config("spark.databricks.delta.snapshotPartitions", "1")
                 .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
                 .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
                 .getOrCreate())
        self.addCleanup(spark.stop)
        spark.sparkContext.setLogLevel("ERROR")
        rows = [('web', u, 'passed') for u in [None, 'guest', *[f'web-{i}' for i in range(1, 7)]]]
        rows.extend([('replay', 'web-5', 'passed'), ('loadtest', 'web-1', 'passed'),
                     ('web', 'web-1', 'duplicate'), ('web', 'web-1', 'late')])
        actual = spark.createDataFrame(rows, 'source string,user_id string,judge_result string').selectExpr(
            '*', "'view' as event_type", "timestamp '2019-11-01 01:00:00' as event_time_utc")
        ids = [f'web-{i}' for i in range(2, 7)]
        if os.getenv("TEST_EXCLUSION_SNAPSHOT"):
            ids = Path(os.environ["TEST_EXCLUSION_SNAPSHOT"]).read_text().splitlines()
        def snapshot(users):
            return spark.createDataFrame([(u,) for u in users], "event_user_id string")
        with tempfile.TemporaryDirectory() as tmp:
            silver = tmp + '/silver_behavior_live'
            output = tmp + '/web_daily_analysis'
            actual.write.format('delta').save(silver)
            read = lambda path: spark.read.format('delta').load(path)
            excluded = snapshot(ids)
            # One separate authenticated web account per exclusion case.
            from web_analysis import eligible_web
            permitted = eligible_web(actual.where("judge_result = 'passed'"), excluded)
            self.assertEqual([r.user_id for r in permitted.select("user_id").collect()], ["web-1"])
            rebuild(spark, silver, 0, output, excluded)
            self.assertEqual([(r.events, r.users) for r in read(output).collect()], [(1, 1)])
            self.assertEqual(read(silver).count(), 12)
            with self.assertRaises(ValueError):
                rebuild(spark, silver, 0, output, snapshot([None]))
            self.assertEqual([(r.events, r.users) for r in read(output).collect()], [(1, 1)])
            with self.assertRaises(ValueError):
                purge_confirmed_withdrawals(spark, silver, ['web-1'], excluded)
            for _ in range(2):
                purge_confirmed_withdrawals(spark, silver, ['web-5'], excluded)
            self.assertEqual(read(silver).count(), 11)
            self.assertEqual(read(silver).where("user_id='web-5'").first().source, 'replay')
            rebuild(spark, silver, 1, output, snapshot(ids + ['web-1']))
            self.assertEqual(read(output).count(), 0)


if __name__ == '__main__':
    unittest.main()
