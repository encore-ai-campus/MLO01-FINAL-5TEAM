import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from delta_paths import action_table


class DeltaPathsTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.root = Path('/state/split/rehearsal-test')

    def tiered(self):
        os.environ.update(DATA06_BRONZE_DELTA_URI='s3a://bucket/bronze/',
                          DATA06_SILVER_DELTA_URI='s3a://bucket/silver/',
                          DATA06_GOLD_DELTA_URI='s3a://bucket/gold/')

    def test_local_path_remains_a_path(self):
        self.assertEqual(action_table(self.root, 'silver_behavior'), self.root / 'silver_behavior')

    def test_legacy_single_root(self):
        os.environ['DATA06_ACTION_DELTA_URI'] = 's3a://bucket/actions/'
        self.assertEqual(action_table(self.root, 'silver_behavior'),
                         's3a://bucket/actions/rehearsal-test/silver_behavior')

    def test_all_layers_and_live_tables(self):
        self.tiered()
        for layer, names in {'bronze': ['bronze_behavior', 'bronze_behavior_live', 'raw'],
                             'silver': ['silver_behavior', 'silver_behavior_live', 'refined', 'rejected'],
                             'gold': ['gold_session_feature', 'feature_history']}.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(action_table(self.root, name),
                                     f's3a://bucket/{layer}/rehearsal-test/{name}')

    def test_tiered_roots_take_precedence(self):
        self.tiered()
        os.environ['DATA06_ACTION_DELTA_URI'] = 's3a://old/actions'
        self.assertEqual(action_table(self.root, 'silver_behavior'),
                         's3a://bucket/silver/rehearsal-test/silver_behavior')

    def test_incomplete_or_blank_layers_fail_before_io(self):
        os.environ['DATA06_BRONZE_DELTA_URI'] = 's3a://bucket/bronze'
        with self.assertRaises(ValueError):
            action_table(self.root, 'silver_behavior')
        self.tiered()
        os.environ['DATA06_GOLD_DELTA_URI'] = '  '
        with self.assertRaises(ValueError):
            action_table(self.root, 'silver_behavior')

    def test_unknown_table_does_not_fall_into_wrong_layer(self):
        self.tiered()
        with self.assertRaises(ValueError):
            action_table(self.root, 'unrecognized_table')


if __name__ == '__main__':
    unittest.main()
