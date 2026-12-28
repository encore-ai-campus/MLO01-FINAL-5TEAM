import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from replay_policy import kafka_read_options, redis_group_id


class KafkaRuntimeTests(unittest.TestCase):
    def test_live_decision_fetch(self):
        self.assertEqual(kafka_read_options(live_decision=True), {
            'kafka.isolation.level': 'read_committed', 'kafka.fetch.max.wait.ms': '50'})

    def test_replay_and_other_sinks_keep_broker_wait(self):
        kafka_read_options(live_decision=True)
        self.assertEqual(kafka_read_options(), {'kafka.isolation.level': 'read_committed'})

    def test_default_group(self):
        self.assertEqual(redis_group_id('run', None), 'run-redis-group')

    def test_generation_keeps_its_own_offsets(self):
        self.assertEqual(redis_group_id('run', {'generation': 'abc'}), 'run-redis-group-abc')

    def test_trial_keeps_run_id_but_uses_separate_group(self):
        self.assertEqual(redis_group_id('run', None, 'trial-data06'), 'trial-data06')

    def test_recovery_cannot_reuse_explicit_group(self):
        with self.assertRaises(ValueError):
            redis_group_id('run', {'generation': 'abc'}, 'trial-data06')

    def test_reject_invalid_or_colliding_group(self):
        for name in ('', '.', '..', 'a/b', ' a', 'a ', 'a\n', 'ㄱ', 'a' * 241,
                     'run-redis-group', 'run-redis-group-abc'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                redis_group_id('run', None, name)


class SparkKafkaOptionTests(unittest.TestCase):
    def test_only_live_decision_passes_fetch_wait(self):
        from importlib.util import find_spec
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        if not all(find_spec(name) for name in ('pyspark', 'redis')):
            self.skipTest('Spark and Redis clients required')
        import refined

        for live, expected in ((True, '50'), (False, None)):
            with self.subTest(live=live), patch.object(refined, 'F'), patch.object(
                    refined, 'parsed_actions'), patch.dict('os.environ', {'DATA06_STARTING_OFFSETS_JSON': ''}):
                spark = MagicMock()
                reader = spark.readStream.format.return_value
                reader.option.return_value = reader
                reader.options.return_value = reader
                args = SimpleNamespace(kafka='broker:9092', topic='actions',
                                       batch_size=100, live_action_clock=live)
                refined.decision_input(spark, args)
                options = reader.options.call_args.kwargs
                self.assertEqual(options['kafka.isolation.level'], 'read_committed')
                self.assertEqual(options.get('kafka.fetch.max.wait.ms'), expected)
                refined.kafka_stream(spark, args, 'actions,refined')
                self.assertNotIn('kafka.fetch.max.wait.ms', reader.options.call_args.kwargs)
