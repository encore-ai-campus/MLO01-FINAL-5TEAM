"""Recovery must read the writer's configured Delta table before touching Redis."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06')]
import recover_redis
from refined import action_table


class StopAtDeltaRead(Exception):
    pass


class RecoveryStorageContractTests(unittest.TestCase):
    def check_location(self, configured, expected):
        spark = MagicMock()
        reader = spark.read.format.return_value
        reader.load.side_effect = StopAtDeltaRead
        args = SimpleNamespace(boundary='{"0": 2}', refined_topic='clean', behavior_boundary=None)
        root = Path('/state/split/test-recovery')
        with patch.dict(os.environ, {'DATA06_ACTION_DELTA_URI': configured}), \
             patch.object(recover_redis, 'delta_committed_offsets', return_value={'0': 2}), \
             patch.object(recover_redis, 'connect_redis') as redis:
            self.assertEqual(str(action_table(root, 'refined')), expected)
            with self.assertRaises(StopAtDeltaRead):
                recover_redis.restore(spark, args, root)
            reader.load.assert_called_once_with(expected)
            redis.assert_not_called()

    def test_default_path_matches_writer(self):
        self.check_location('', str(Path('/state/split/test-recovery/refined')))

    def test_s3a_path_matches_writer(self):
        self.check_location('s3a://contract-test/actions/',
                            's3a://contract-test/actions/test-recovery/refined')

    def test_file_uri_matches_writer(self):
        self.check_location('file:///state/object-tables',
                            'file:///state/object-tables/test-recovery/refined')


if __name__ == '__main__':
    unittest.main(verbosity=2)
