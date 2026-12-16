import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from spark_memory import LIMITS, memory_options


class DriverMetadataPolicyTests(unittest.TestCase):
    def test_defaults_bound_metadata_without_changing_heap_or_business_policy(self):
        settings = memory_options({})
        self.assertEqual(settings['spark.databricks.delta.maxSnapshotLineageLength'], '10')
        self.assertEqual(settings['spark.sql.ui.retainedExecutions'], '20')
        self.assertFalse(any('memory' in key.lower() or 'watermark' in key.lower() for key in settings))

    def test_explicit_spark_submit_values_take_precedence(self):
        key = 'spark.sql.ui.retainedExecutions'
        options = memory_options({'DATA06_UI_RETAINED_EXECUTIONS': '3'}, {key: '100'})
        self.assertNotIn(key, options)

    def test_environment_override_and_invalid_values_fail_before_start(self):
        self.assertEqual(memory_options({'DATA06_DELTA_SNAPSHOT_LINEAGE': '7'})[
            'spark.databricks.delta.maxSnapshotLineageLength'], '7')
        for value in ('0', '-1', '1.5', 'bad', ''):
            with self.subTest(value=value), self.assertRaises(ValueError):
                memory_options({'DATA06_DELTA_SNAPSHOT_LINEAGE': value})

    def test_supplied_environment_is_not_mutated(self):
        environment = {'DATA06_UI_RETAINED_JOBS': '12'}
        before = dict(environment)
        memory_options(environment)
        self.assertEqual(environment, before)


if __name__ == '__main__':
    unittest.main()
