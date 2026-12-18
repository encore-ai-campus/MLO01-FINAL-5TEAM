"""No Spark, Kafka, Redis, network or deployment settings are needed here."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data09'))
import exploration_collector as collector


CUTOFF = datetime(2026, 1, 1, tzinfo=timezone.utc)
ACTIVE = ('run-a', 'replaying', CUTOFF)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.db = Mock()
        self.db.connection_pool.connection_kwargs = {'db': 0}
        self.db.hmget.return_value = ACTIVE
        self.db.eval.return_value = 1
        self.db.get.return_value = '{"items":{}}'
        self.source = Mock(spark=object(), table='bronze')
        self.source.model_id.return_value = 'model-a'
        self.source.end_offsets.return_value = {0: 12, 1: 4}
        self.source.committed.return_value = (7, {0: 12, 1: 5})
        self.source.checked_version.return_value = 23
        self.rows = self.enterContext(patch.object(collector, 'delta_rows', return_value=[]))
        self.log = self.enterContext(patch.object(collector, 'log'))
        self.sleep = self.enterContext(patch.object(collector.time, 'sleep'))

    def test_wait_then_publish_at_observed_version_and_cutoff(self):
        self.source.committed.side_effect = [(6, {0: 11, 1: 50}), (7, {0: 12, 1: 51})]
        collector.tick(self.db, self.source)
        self.sleep.assert_called_once_with(3)
        self.source.end_offsets.assert_called_once()
        self.source.checked_version.assert_called_once()
        self.rows.assert_called_once_with(self.source.spark, 'bronze', version=23, run='run-a',
                                          model='model-a', cutoff=CUTOFF)
        self.db.eval.assert_called_once()
        _, count, key, payload = self.db.eval.call_args.args
        self.assertEqual((count, key), (1, 'rec:bandit:exploration:run-a:model-a'))
        self.assertEqual(json.loads(payload), dict(run='run-a', model='model-a', slot=10,
                                                   cutoff=CUTOFF.isoformat(timespec='microseconds'), items={}))

    def test_partition_mismatch_or_lag_cannot_publish(self):
        for offsets in ({0: 12}, {0: 12, 1: 5, 2: 0}, {0: 11, 1: 500}):
            with self.subTest(offsets=offsets), patch.object(collector.time, 'monotonic', side_effect=[0, 38]):
                self.source.committed.return_value = (7, offsets)
                collector.tick(self.db, self.source)
                self.assertEqual(self.log.call_args.args[0], 'waiting_for_commit')
        self.source.checked_version.assert_not_called()
        self.sleep.assert_not_called()
        self.db.eval.assert_not_called()

    def test_no_replay_never_writes_or_blocks(self):
        self.db.hmget.return_value = (None, 'no_replay', None)
        collector.tick(self.db, self.source)
        self.assertEqual(self.log.call_args.args[0], 'no_replay')
        self.source.committed.return_value = (6, {0: 11, 1: 4})
        collector.tick(self.db, self.source)
        self.sleep.assert_not_called()
        self.rows.assert_not_called()
        self.db.eval.assert_not_called()

    def test_guard_after_read(self):
        for model, latest in [('model-b', ACTIVE), ('model-a', ('run-b', 'replaying', CUTOFF)),
                              ('model-a', (None, 'no_replay', None))]:
            with self.subTest(model=model, latest=latest):
                self.source.model_id.side_effect = ['model-a', model]
                self.db.hmget.side_effect = [ACTIVE, latest]
                with self.assertRaisesRegex(ValueError, 'changed'):
                    collector.tick(self.db, self.source)
        self.assertEqual(self.rows.call_count, 3)
        self.db.eval.assert_not_called()

    def test_clock_window_and_allowed_pauses(self):
        for status, delay, writes in [('replaying', -1, 0), ('operator_paused', 0, 1),
                                      ('waiting_daily_batch', 120, 1), ('replaying', 121, 0)]:
            with self.subTest(status=status, delay=delay):
                self.db.eval.reset_mock()
                self.db.hmget.side_effect = [ACTIVE, ('run-a', status, CUTOFF + timedelta(seconds=delay))]
                collector.tick(self.db, self.source)
                self.assertEqual(self.db.eval.call_count, writes)

    def test_invalid_clock_or_failed_read_never_initializes_empty_state(self):
        self.db.hmget.return_value = ('run-a', 'unknown', CUTOFF)
        with self.assertRaises(ValueError):
            collector.tick(self.db, self.source)
        self.db.hmget.return_value = ACTIVE
        self.rows.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            collector.tick(self.db, self.source)
        self.db.eval.assert_not_called()

    def test_no_writes_to_other_database(self):
        self.db.connection_pool.connection_kwargs['db'] = 1
        with self.assertRaises(ValueError):
            collector.tick(self.db, self.source)
        self.rows.assert_not_called()
        self.db.eval.assert_not_called()


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.source = collector.FeedbackSource(Mock(), Mock(), table='bronze', checkpoint='cp/',
                                               pointer='current.json', topic='feedback')

    def test_use_highest_committed_batch_only(self):
        fs = Mock()
        entries = [Mock() for _ in range(4)]
        for entry, name in zip(entries, ['.11.crc', '9', '10', 'metadata']):
            entry.getPath.return_value.getName.return_value = name
        fs.listStatus.return_value = entries
        self.source.filesystem = Mock(return_value=(fs, 'commits'))
        self.source.read = Mock(return_value='v1\n{}\n{"feedback":{"0":12,"1":0}}\n')
        self.assertEqual(self.source.committed(), (10, {0: 12, 1: 0}))
        self.source.filesystem.assert_called_once_with('cp/commits')
        self.source.read.assert_called_once_with('cp/offsets/10')
        self.source.read.return_value = 'v1\n{}\n{"feedback":{"0":1.5}}'
        with self.assertRaises(ValueError):
            self.source.committed()

    def test_empty_commit_directory_does_not_read_uncommitted_offsets(self):
        fs = Mock()
        fs.listStatus.return_value = []
        self.source.filesystem = Mock(return_value=(fs, 'commits'))
        self.source.read = Mock()
        self.assertEqual(self.source.committed(), (None, {}))
        self.source.read.assert_not_called()

    def test_partition_error_prevents_partial_snapshot(self):
        meta = SimpleNamespace(error=None, partitions={
            0: SimpleNamespace(error=None), 1: SimpleNamespace(error='unavailable')})
        self.source.consumer.list_topics.return_value.topics = {'feedback': meta}
        with patch.dict(sys.modules, {'confluent_kafka': SimpleNamespace(TopicPartition=Mock())}):
            with self.assertRaisesRegex(ValueError, 'topic unavailable'):
                self.source.end_offsets()
        self.source.consumer.get_watermark_offsets.assert_not_called()

    def test_only_nullable_exploration_boolean_is_accepted(self):
        delta = Mock()
        delta.forPath.return_value.history.return_value.select.return_value.first.return_value = (23,)
        reader = self.source.spark.read.format.return_value
        field = Mock(nullable=True)
        field.dataType.simpleString.return_value = 'boolean'
        reader.option.return_value.load.return_value.schema = {'is_exploration': field}
        with patch.dict(sys.modules, {'delta.tables': SimpleNamespace(DeltaTable=delta)}):
            self.assertEqual(self.source.checked_version(), 23)
            reader.option.assert_called_once_with('versionAsOf', 23)
            field.nullable = False
            with self.assertRaises(ValueError):
                self.source.checked_version()
            field.nullable = True
            field.dataType.simpleString.return_value = 'string'
            with self.assertRaises(ValueError):
                self.source.checked_version()

    def test_model_pointer_validation(self):
        self.source.read = Mock(return_value='{"rec_model_version":"rec-1.0"}')
        self.assertEqual(self.source.model_id(), 'rec-1.0')
        self.source.read.return_value = '{"rec_model_version":"unknown:version"}'
        with self.assertRaises(ValueError):
            self.source.model_id()


if __name__ == '__main__':
    unittest.main()
