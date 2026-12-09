"""Real tiny Parquet input, local Redis/Lua, and a deterministic replay clock."""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

# Match the production worker's data06 import path without relying on the
# unrelated feedback tests to set sys.path first.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))

try:
    import fakeredis
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    fakeredis = pa = pq = None

from data06 import event_schema as fields
from reco.replay_parquet import ReplayClock, replay, replay_to_kafka
from reco.replay_status import RedisReplayStatus
from reco.replay_resume import boundary_context, canonical, publish_signal, request_id
from reco.replay_boundaries import record_boundary


class AdvancingClock(ReplayClock):
    """Jump idle wall time, keeping speed=10 and the real boundary logic."""
    def __init__(self, start, speed, **kwargs):
        self.wall = [0.0]
        super().__init__(start, speed, now=lambda: self.wall[0], **kwargs)

    def emit_at(self, at, emit):
        with self.changed:
            if not self.paused and not self.batch_wait:
                delta = at - self._position(self.now())
                if delta > 0:
                    self.wall[0] += delta / self.speed + .0001
        return super().emit_at(at, emit)


@unittest.skipUnless(fakeredis and pa, 'Local fakeredis[lua] and pyarrow required')
class BoundaryRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / 'workload.parquet'
        self.client = fakeredis.FakeRedis(decode_responses=True, version=(8, 2))
        self.addCleanup(self.client.close)
        self.sent = []
        self.rows = []
        for index, at in enumerate(['2019-11-01T23:59:59Z', '2019-11-02T00:00:01Z',
                                    '2019-11-03T00:00:01Z', '2019-11-03T00:00:02Z']):
            self.rows.append({fields.EVENT_TIME: datetime.fromisoformat(at.replace('Z', '+00:00')),
                              'source_file': '2019-Nov.csv.gz', 'source_row': index,
                              fields.EVENT_ID: f'2019-Nov.csv.gz:{index}'})
        pq.write_table(pa.Table.from_pylist(self.rows), self.source)

    def status(self, **kwargs):
        return RedisReplayStatus(self.client, 'boundary-local', lambda: {'0': len(self.sent), '1': 0},
                                 interval=.01, boundary_delay=0, behavior_topic='local-actions', **kwargs)

    def records(self):
        return {at: json.loads(raw) for at, raw in
                self.client.hgetall('rec:replay:boundaries:boundary-local').items()}

    def run_replay(self, status, **kwargs):
        with patch('reco.replay_parquet.ReplayClock', AdvancingClock):
            return replay(self.source, None, 10, sink=self.sent.append, redis_status=status, **kwargs)

    def test_continuous_two_boundaries_and_final_day_using_real_parquet(self):
        status = self.status(no_day_pause=True)
        observed = []
        original = status.at_boundary
        def crossing(at):
            original(at)
            observed.append((status.clock.batch_wait, self.client.hget(status.key, 'status'),
                             status.clock.status()['replay_time']))
        status.at_boundary = crossing
        self.assertEqual(self.run_replay(status), 4)
        records = self.records()
        self.assertEqual(sorted(records), ['2019-11-02T00:00:00Z', '2019-11-03T00:00:00Z',
                                          '2019-11-04T00:00:00Z'])
        self.assertEqual([r['record_kind'] for r in records.values()], ['day_boundary', 'day_boundary', 'final'])
        self.assertEqual([r['behavior_end_offsets'] for r in records.values()],
                         [{'0': 1, '1': 0}, {'0': 2, '1': 0}, {'0': 4, '1': 0}])
        self.assertTrue(all(not waiting and state == 'replaying' for waiting, state, _ in observed))
        self.assertLess(observed[0][2], observed[1][2])
        self.assertEqual(records['2019-11-04T00:00:00Z']['input_end_reason'], 'source_exhausted')
        self.assertEqual([r[fields.EVENT_ID] for r in self.sent], [r[fields.EVENT_ID] for r in self.rows])
        self.assertEqual(status.clock.speed, 10)
        self.assertEqual(self.client.ttl('rec:replay:boundaries:boundary-local'), -1)
        if directory := os.getenv('REPLAY_TEST_EVIDENCE_DIR'):
            dest = Path(directory); dest.mkdir(parents=True, exist_ok=True)
            (dest / 'tiny-input.parquet').write_bytes(self.source.read_bytes())
            (dest / 'continuous-evidence.json').write_text(json.dumps({
                'records': records, 'boundary_observations': observed,
                'emitted_event_ids': [r[fields.EVENT_ID] for r in self.sent],
                'speed': status.clock.speed}, ensure_ascii=False, indent=2), encoding='utf-8')

    def test_default_stops_until_each_manual_resume(self):
        status = self.status()
        errors = []
        def run():
            try: self.run_replay(status)
            except BaseException as exc: errors.append(exc)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        for boundary, sent_count in [('2019-11-02T00:00:00Z', 1), ('2019-11-03T00:00:00Z', 2)]:
            deadline = time.monotonic() + 5
            while self.client.hget(status.key, 'boundary_time_utc') != boundary:
                if errors: raise errors[0]
                if time.monotonic() > deadline: self.fail('Default replay did not stop at boundary')
                time.sleep(.01)
            self.assertEqual(len(self.sent), sent_count)
            self.assertTrue(status.clock.batch_wait)
            self.assertEqual(self.client.hget(status.key, 'status'), 'waiting_daily_batch')
            # No batch result or successful batch signal is needed for operator resume.
            status.clock.set_paused(False)
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(self.sent), 4)

    def test_pm_remote_resume_has_no_batch_results_gate(self):
        status = self.status(remote_resume=True)
        errors = []
        def run():
            try: self.run_replay(status)
            except BaseException as exc: errors.append(exc)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        for boundary in ['2019-11-02T00:00:00Z', '2019-11-03T00:00:00Z']:
            deadline = time.monotonic() + 5
            while self.client.hget(status.key, 'boundary_time_utc') != boundary:
                if errors: raise errors[0]
                if time.monotonic() > deadline: self.fail('PM control boundary not advertised')
                time.sleep(.01)
            state = self.client.hgetall(status.key)
            ctx = boundary_context(status.run_id, boundary, state['behavior_topic'],
                                   json.loads(state['behavior_end_offsets']))
            signal = dict(schema_version=1, command='resume_at_boundary', **ctx,
                          request_id=request_id(ctx['boundary_id']), issued_at_utc='2026-12-09T00:00:00Z')
            self.assertNotIn('results', signal)
            self.assertEqual(publish_signal(self.client, signal), 'published')
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(self.sent), 4)

    def test_max_events_final_record_does_not_claim_month_completion(self):
        self.run_replay(self.status(no_day_pause=True), max_events=2)
        records = self.records()
        final = records['2019-11-03T00:00:00Z']
        self.assertEqual(final['record_kind'], 'final')
        self.assertEqual(final['input_end_reason'], 'max_events')
        self.assertEqual(final['last_emitted_event_time_utc'], '2019-11-02T00:00:01Z')
        self.assertEqual(final['behavior_end_offsets'], {'0': 2, '1': 0})

    def test_boundary_records_are_immutable(self):
        ctx = boundary_context('boundary-local', '2019-11-02T00:00:00Z', 'local-actions', {'0': 1})
        first = record_boundary(self.client, ctx, kind='day_boundary')
        self.assertEqual(record_boundary(self.client, ctx, kind='day_boundary'), first)
        other = boundary_context('boundary-local', '2019-11-02T00:00:00Z', 'local-actions', {'0': 2})
        with self.assertRaises(ValueError): record_boundary(self.client, other, kind='day_boundary')
        self.assertEqual(json.loads(self.client.hget('rec:replay:boundaries:boundary-local', ctx['boundary_time_utc'])), first)

    def test_continuous_mode_skips_old_six_second_batch_wait(self):
        status = self.status(no_day_pause=True)
        status.boundary_delay = 6
        with patch('reco.replay_status.monotonic', side_effect=AssertionError('No fixed boundary wait in continuous mode')):
            self.assertEqual(self.run_replay(status), 4)

    def test_mode_conflict_is_rejected(self):
        with self.assertRaises(ValueError): self.status(no_day_pause=True, remote_resume=True)

    def test_end_limit_final_record_keeps_actual_end_scope(self):
        end = datetime.fromisoformat('2019-11-02T12:00:00+00:00')
        self.run_replay(self.status(no_day_pause=True), end=end)
        final = self.records()['2019-11-03T00:00:00Z']
        self.assertEqual(final['input_end_reason'], 'end_limit')
        self.assertEqual(final['configured_end_utc'], '2019-11-02T12:00:00Z')
        self.assertEqual(final['behavior_end_offsets'], {'0': 2, '1': 0})

    def test_gap_days_each_keep_separate_boundary_records(self):
        rows = [self.rows[0], {**self.rows[-1], fields.EVENT_TIME:
                datetime.fromisoformat('2019-11-04T00:00:01+00:00')}]
        pq.write_table(pa.Table.from_pylist(rows), self.source)
        self.run_replay(self.status(no_day_pause=True))
        records = self.records()
        self.assertEqual(sorted(records), [f'2019-11-{day:02d}T00:00:00Z' for day in (2, 3, 4, 5)])
        self.assertTrue(all(records[f'2019-11-{day:02d}T00:00:00Z']['behavior_end_offsets'] == {'0': 1, '1': 0}
                            for day in (2, 3, 4)))

    def test_pm_cli_process_sends_resume_without_result_files(self):
        import redis
        server = fakeredis.TcpFakeServer(('127.0.0.1', 0), server_version=(8, 2))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host, port = server.server_address
        client = redis.Redis(host=host, port=port, db=0, decode_responses=True, socket_timeout=5)
        self.addCleanup(client.close)
        ctx = boundary_context('pm-cli-local', '2019-11-02T00:00:00Z', 'local-actions', {'0': 10})
        client.hset('rec:clock:pm-cli-local', mapping={
            **{k: v for k, v in ctx.items() if k != 'behavior_end_offsets'},
            'behavior_end_offsets': canonical(ctx['behavior_end_offsets']), 'status': 'waiting_daily_batch'})
        args = [sys.executable, '-m', 'reco.replay_resume', '--run-id', 'pm-cli-local',
                '--boundary-time-utc', ctx['boundary_time_utc'], '--redis-url', f'redis://{host}:{port}/0']
        for expected in ('published', 'already_published'):
            run = subprocess.run(args, capture_output=True, text=True, timeout=20,
                                 env={**os.environ, 'DATA06_REDIS_SENTINELS': '', 'DATA06_REDIS_SENTINEL_MASTER': ''})
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)['status'], expected)
        signal = json.loads(client.hget('rec:replay:resume:pm-cli-local', ctx['boundary_id']))
        self.assertEqual(signal['command'], 'resume_at_boundary')
        self.assertNotIn('results', signal)
        self.assertEqual(client.hlen('rec:replay:resume:pm-cli-local'), 1)


@unittest.skipUnless(fakeredis, 'Local fakeredis[lua] required')
class AcknowledgedPositionTests(unittest.TestCase):
    def test_offsets_come_from_producer_ack_not_future_topic_end(self):
        client = fakeredis.FakeRedis(decode_responses=True)
        self.addCleanup(client.close)
        snapshots, queue, config = [], [], []
        messages = [(0, 5), (1, 9), (0, 6)]
        class Producer:
            def __init__(self, value): config.append(value)
            def produce(self, topic, **kwargs):
                p, offset = messages.pop(0)
                queue.append((kwargs['on_delivery'], SimpleNamespace(partition=lambda: p, offset=lambda: offset)))
            def poll(self, timeout):
                cb, message = queue.pop(0); cb(None, message)
            def flush(self, timeout): return 0
        kafka = SimpleNamespace(Producer=Producer, KafkaException=RuntimeError)
        tool = SimpleNamespace(open_consumer=Mock(return_value=Mock()),
                               topic_bounds=Mock(return_value={'0': (0, 5), '1': (0, 9)}))
        args = SimpleNamespace(speed=10, decision_id_retention_seconds=None, kafka_in_flight=100,
                               kafka_bootstrap='local', kafka_topic='local-actions', kafka_user_key=True,
                               redis_clock_url='redis://localhost:1/0', replay_run_id='ack-local',
                               remote_control=False, no_day_pause=True, interactive=False,
                               source=Path('unused'), max_events=None, start=None, end=None)
        def fake_replay(*unused, sink, redis_status, **kwargs):
            for index in range(2): sink({fields.USER_ID: 1, fields.EVENT_ID: str(index)})
            snapshots.append(redis_status.positions())
            # A foreign producer can advance Kafka's end; we must not query it again.
            tool.topic_bounds.return_value = {'0': (0, 9999), '1': (0, 9999)}
            sink({fields.USER_ID: 1, fields.EVENT_ID: '2'})
            snapshots.append(redis_status.positions())
            return 3
        with patch.dict('sys.modules', {'confluent_kafka': kafka, 'data06.tool_kafka': tool}), \
                patch('data06.redis_connection.connect_redis', return_value=client), \
                patch('reco.replay_parquet.replay', side_effect=fake_replay):
            self.assertEqual(replay_to_kafka(args), 3)
        self.assertEqual(snapshots, [{'0': 6, '1': 10}, {'0': 7, '1': 10}])
        tool.topic_bounds.assert_called_once()
        self.assertEqual(config[0]['acks'], 'all')
        self.assertTrue(config[0]['enable.idempotence'])


if __name__ == '__main__':
    unittest.main()
