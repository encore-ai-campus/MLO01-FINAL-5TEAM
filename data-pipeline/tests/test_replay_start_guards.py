"""Reject reused runs and missing clock configuration before emitting anything."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'data06'))
try:
    import fakeredis
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    fakeredis = pa = pq = None

from data06 import event_schema as fields
from reco.replay_parquet import ReplayClock, replay, replay_to_kafka, validate_replay_runtime_options
from reco.replay_status import RedisReplayStatus

EMPTY_ENV = dict.fromkeys(('REPLAY_REDIS_CLOCK_URL', 'DATA06_REDIS_URL',
                          'DATA06_REDIS_SENTINELS', 'DATA06_REDIS_SENTINEL_MASTER'), '')


class ReplayRuntimeOptionTests(unittest.TestCase):
    def args(self, **updates):
        return SimpleNamespace(**dict({'remote_control': False, 'no_day_pause': False,
                                       'interactive': False, 'replay_run_id': None,
                                       'redis_clock_url': None}, **updates))

    def test_both_new_modes_reject_missing_id_or_redis_before_producer_creation(self):
        producer = Mock()
        with patch.dict(os.environ, EMPTY_ENV), patch.dict(sys.modules, {
                'confluent_kafka': SimpleNamespace(Producer=producer, KafkaException=RuntimeError)}):
            for mode in ('remote_control', 'no_day_pause'):
                for config in ({}, {'redis_clock_url': 'redis://localhost:1/0'}, {'replay_run_id': 'guard-local'}):
                    with self.subTest(mode=mode, config=config), self.assertRaises(ValueError):
                        replay_to_kafka(self.args(**{mode: True}, **config))
        producer.assert_not_called()

    def test_direct_cli_missing_configuration_exits_before_clients_or_source(self):
        env = {**os.environ, **EMPTY_ENV, 'REPLAY_RUN_ID': '',
               'DATA06_REPLAY_REMOTE_CONTROL': '0', 'DATA06_REPLAY_NO_DAY_PAUSE': '0'}
        for flag in ('--no-day-pause', '--remote-control'):
            for config in ([], ['--replay-run-id', 'guard-local'],
                           ['--redis-clock-url', 'redis://localhost:1/0']):
                with self.subTest(flag=flag, config=config):
                    result = subprocess.run([sys.executable, '-m', 'reco.replay_parquet',
                                             '/does-not-exist/input.parquet', '--kafka-bootstrap',
                                             'not-connected:9092', '--kafka-topic', 'guard-actions',
                                             flag, *config], cwd=ROOT, env=env,
                                            capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stdout, '')
                    self.assertIn('error:', result.stderr)
                    self.assertNotIn('ModuleNotFoundError', result.stderr)

    def test_explicit_url_and_complete_sentinel_configuration_are_supported(self):
        for mode in ('remote_control', 'no_day_pause'):
            with patch.dict(os.environ, EMPTY_ENV):
                result = validate_replay_runtime_options(self.args(
                    **{mode: True}, replay_run_id='guard-local', redis_clock_url='redis://localhost:1/0'))
                self.assertEqual(result, ('redis://localhost:1/0', 'guard-local', True))
            with patch.dict(os.environ, {**EMPTY_ENV, 'DATA06_REDIS_SENTINELS': 'sentinel:26379',
                                         'DATA06_REDIS_SENTINEL_MASTER': 'team-master'}):
                self.assertEqual(validate_replay_runtime_options(self.args(
                    **{mode: True}, replay_run_id='guard-local')), (None, 'guard-local', True))

    def test_partial_sentinel_configuration_and_invalid_run_are_rejected(self):
        with patch.dict(os.environ, {**EMPTY_ENV, 'DATA06_REDIS_SENTINELS': 'sentinel:26379'}):
            with self.assertRaises(ValueError):
                validate_replay_runtime_options(self.args(no_day_pause=True,
                    replay_run_id='guard-local', redis_clock_url='redis://localhost:1/0'))
        with patch.dict(os.environ, EMPTY_ENV):
            for run_id in ('', 'current', 'bad run', 'UPPER'):
                with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                    validate_replay_runtime_options(self.args(no_day_pause=True,
                        replay_run_id=run_id, redis_clock_url='redis://localhost:1/0'))

    def test_legacy_output_without_clock_remains_available(self):
        with patch.dict(os.environ, EMPTY_ENV):
            self.assertEqual(validate_replay_runtime_options(self.args()), (None, None, False))
        with patch.dict(os.environ, {**EMPTY_ENV, 'DATA06_REDIS_URL': 'redis://localhost:1/0'}):
            self.assertEqual(validate_replay_runtime_options(self.args()), (None, None, False))


@unittest.skipUnless(fakeredis and pa, 'Local fakeredis[lua] and pyarrow required')
class ReplayRunReuseTests(unittest.TestCase):
    def test_second_launch_same_id_rejected_before_source_read_in_default_and_continuous_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'one-row.parquet'
            pq.write_table(pa.Table.from_pylist([{
                fields.EVENT_TIME: datetime.fromisoformat('2019-11-01T01:00:00+00:00'),
                'source_file': '2019-Nov.csv.gz', 'source_row': 0,
                fields.EVENT_ID: '2019-Nov.csv.gz:0'}]), source)
            for continuous in (False, True):
                with self.subTest(continuous=continuous):
                    client = fakeredis.FakeRedis(decode_responses=True, version=(8, 2))
                    try:
                        sent = []
                        make = lambda: RedisReplayStatus(client, 'guard-local', lambda: {'0': len(sent)},
                            interval=.01, boundary_delay=0, no_day_pause=continuous, behavior_topic='guard-actions')
                        self.assertEqual(replay(source, None, 10, sink=sent.append, redis_status=make()), 1)
                        before = client.hgetall('rec:replay:boundaries:guard-local')
                        second_sink = Mock()
                        with patch('reco.replay_parquet.events_in_order') as reader:
                            with self.assertRaisesRegex(ValueError, 'already has boundary records'):
                                replay(source, None, 10, sink=second_sink, redis_status=make())
                        reader.assert_not_called()
                        second_sink.assert_not_called()
                        self.assertEqual(client.hgetall('rec:replay:boundaries:guard-local'), before)
                        self.assertEqual(len(sent), 1)
                    finally:
                        client.close()

    def test_recheck_under_writer_lock_prevents_startup_race(self):
        client = fakeredis.FakeRedis(decode_responses=True)
        self.addCleanup(client.close)
        status = RedisReplayStatus(client, 'guard-local', lambda: {'0': 0}, behavior_topic='guard-actions')
        status.assert_run_available()
        client.hset('rec:replay:boundaries:guard-local', '2019-11-02T00:00:00Z', '{}')
        with patch.object(status, '_initialize') as initialize:
            with self.assertRaisesRegex(ValueError, 'already has boundary records'):
                status.start(ReplayClock(0, 10))
            initialize.assert_not_called()
        self.assertFalse(status.lock.owned())

    def test_remote_flag_alone_does_not_allow_reusing_a_completed_run(self):
        client = fakeredis.FakeRedis(decode_responses=True)
        self.addCleanup(client.close)
        client.hset('rec:replay:boundaries:guard-local', '2019-11-02T00:00:00Z', '{}')
        status = RedisReplayStatus(client, 'guard-local', lambda: {'0': 0},
                                   remote_resume=True, behavior_topic='guard-actions')
        with self.assertRaisesRegex(ValueError, 'already has boundary records'):
            status.prepare_remote_replay('/not-opened/input.parquet', 10, None, None)
        self.assertFalse(client.exists(status.resume_checkpoint_key))


if __name__ == '__main__':
    unittest.main(verbosity=2)
