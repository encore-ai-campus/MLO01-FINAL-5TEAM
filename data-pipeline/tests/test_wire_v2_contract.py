"""Regression contracts for PR #141's wire-version and Sentinel review."""
import ast
from importlib.util import find_spec
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'data06'), str(ROOT / 'data09')]
from redis_connection import connect_redis


class WireContractTests(unittest.TestCase):
    def test_sentinel_wins_over_a_direct_url(self):
        with patch.dict(os.environ, {'DATA06_REDIS_SENTINELS': 'a:26379,b:26379',
                                     'DATA06_REDIS_SENTINEL_MASTER': 'features'}, clear=True):
            with patch('redis_connection.Sentinel') as sentinel, patch('redis_connection.Redis.from_url') as direct:
                connect_redis('redis://obsolete:6379/0')
                sentinel.return_value.master_for.assert_called_once()
                self.assertEqual(sentinel.return_value.master_for.call_args.args, ('features',))
                direct.assert_not_called()

    def test_incomplete_sentinel_settings_fail(self):
        with patch.dict(os.environ, {'DATA06_REDIS_SENTINELS': 'a:26379'}, clear=True):
            with self.assertRaises(ValueError):
                connect_redis()

    def test_bootstrap_and_clock_use_shared_connection(self):
        for path in ('data09/bootstrap_state.py', 'reco/replay_parquet.py', 'reco/replay_redis.py',
                     'data06/dashboard.py', 'data06/verify.py'):
            tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
            calls = [ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
            if path == 'reco/replay_parquet.py':
                self.assertTrue(any(isinstance(n, ast.ImportFrom) and n.module == 'reco.replay_redis'
                                    and any(a.name == 'clock_client' for a in n.names)
                                    for n in ast.walk(tree)))
                self.assertIn('clock_client', calls, path)
            else:
                self.assertIn('connect_redis', calls, path)
            self.assertFalse(any(name.endswith('Redis.from_url') for name in calls), path)

    @unittest.skipUnless(find_spec('botocore'), 'Run in the documented Spark/S3 verification environment')
    def test_v2_list_metadata_and_version_are_required(self):
        from publish_fallback_popularity import verify_list
        item = dict(product_id='100', rank=1, buyer_count=2, category_id='2053013555631882655',
                    category_code=None, brand=None, price=0)
        doc = dict(format_version=2, list_version='pop-20191101T000000Z-r2', replay_run_id='base',
                   publish_request_id='daily', data_cutoff_at='2019-11-01T00:00:00Z',
                   generated_at='2026-12-01T00:00:00Z', window_days=7, overall=[item], by_category={})
        self.assertEqual(verify_list(json.dumps(doc).encode())['overall'][0]['category_id'], item['category_id'])
        with self.assertRaises(ValueError):
            verify_list(json.dumps(dict(doc, format_version=1)).encode())
        for field in ('category_id', 'category_code', 'brand', 'price'):
            broken = json.loads(json.dumps(doc))
            del broken['overall'][0][field]
            with self.assertRaises(ValueError, msg=field):
                verify_list(json.dumps(broken).encode())


@unittest.skipUnless(find_spec('pyspark'), 'Run with the team Spark image')
class SparkWireVersionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pyspark.sql import SparkSession
        cls.spark = (SparkSession.builder.master('local[1]')
                     .config('spark.ui.enabled', 'false')
                     .config('spark.sql.session.timeZone', 'UTC').getOrCreate())

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def test_v1_ignores_extra_v2_timestamps(self):
        self.assert_version_time('1', '2019-11-01T00:00:00.000Z')

    def test_v2_uses_v2_timestamps(self):
        self.assert_version_time('2', '2019-11-02T00:00:00.000Z')

    def assert_version_time(self, version, expected):
        from refined import parsed_actions
        from delta_contract import behavior_rows
        from redis_contract import parse_time
        event = dict(schema_version=version, source='web', event_time_utc='2019-11-01T00:00:00.000Z',
                     replay_time_utc='2019-11-01T00:00:00.000Z', produced_at_utc='2019-11-01T00:00:00.000Z',
                     occurred_at='2019-11-02T00:00:00.000Z', replay_clock_at='2019-11-02T00:00:00.000Z',
                     produced_at='2019-11-02T00:00:00.000Z')
        raw = self.spark.createDataFrame([(0, 0, json.dumps(event))], 'partition int, offset long, value string')
        result = parsed_actions(raw, include_web=True).first()
        self.assertEqual(result.event.event_time, expected)
        # collect() converts TimestampType through the Python host timezone.
        # Compare the stored instant as epoch seconds, independent of KST/UTC.
        stored = behavior_rows(raw, 'test').selectExpr('cast(event_time_utc as long) as epoch').first()
        self.assertEqual(result.event_ms, int(parse_time(expected).timestamp() * 1000))
        self.assertEqual(stored.epoch, int(parse_time(expected).timestamp()))


if __name__ == '__main__':
    unittest.main()
