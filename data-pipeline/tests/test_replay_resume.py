"""Local Redis emulation with Lua and independent receiver process restarts."""
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))

try:
    import fakeredis
    import redis
except ImportError:
    fakeredis = redis = None

from reco.replay_parquet import ReplayClock
from reco.replay_resume import (RemoteBatchResume, boundary_context, canonical,
                                publish_signal, request_id)
from reco.replay_status import RedisReplayStatus


def context(day=2):
    return boundary_context('local-run', f'2019-11-{day:02d}T00:00:00Z',
                            'local-actions', {'0': 10 * day, '1': 20 * day})


def signal_for(ctx):
    return dict(schema_version=1, command='resume_at_boundary',
                request_id=request_id(ctx['boundary_id']), **ctx,
                issued_at_utc='2026-12-09T00:00:00Z')


def waiting(ctx):
    at = datetime.fromisoformat(ctx['boundary_time_utc'].replace('Z', '+00:00')).timestamp()
    clock = ReplayClock(at, 10, now=lambda: 0)
    clock.remote_batch_control = True
    clock.wait_at_boundary(at, at + 86400)
    clock.allow_batch_resume()
    return clock


def advertise(client, ctx):
    client.hset('rec:clock:' + ctx['replay_run_id'], mapping={
        **{k: v for k, v in ctx.items() if k != 'behavior_end_offsets'},
        'behavior_end_offsets': canonical(ctx['behavior_end_offsets']),
        'status': 'waiting_daily_batch'})


@unittest.skipUnless(fakeredis is not None, 'fakeredis[lua] is required for local Redis tests')
class RemoteResumeTests(unittest.TestCase):
    def setUp(self):
        self.client = fakeredis.FakeRedis(decode_responses=True, db=0, version=(8, 2))
        self.addCleanup(self.client.close)
        self.ctx = context()
        self.clock = waiting(self.ctx)
        self.logs = []
        self.control = RemoteBatchResume(self.client, self.ctx, log=self.logs.append)
        advertise(self.client, self.ctx)

    def put(self, signal):
        self.client.hset(self.control.signal_key, self.ctx['boundary_id'], canonical(signal))

    def test_no_signal_and_other_run_or_boundary_keep_waiting(self):
        self.assertFalse(self.control.poll(self.clock))
        other = context(3)
        self.client.hset(self.control.signal_key, other['boundary_id'], canonical(signal_for(other)))
        self.client.hset('rec:replay:resume:another-run', self.ctx['boundary_id'], canonical(signal_for(self.ctx)))
        self.assertFalse(self.control.poll(self.clock))
        self.assertTrue(self.clock.batch_wait)
        self.assertEqual(self.client.hlen(self.control.ack_key), 0)

    def test_foreign_fields_under_current_field_are_rejected(self):
        for name, value in [('replay_run_id', 'other-run'), ('boundary_time_utc', '2019-11-03T00:00:00Z'),
                            ('behavior_topic', 'other-topic'), ('behavior_end_offsets', {'0': 999}),
                            ('request_id', 'not-a-uuid'), ('boundary_id', 'b' * 64)]:
            with self.subTest(name=name):
                signal = signal_for(self.ctx)
                signal[name] = value
                self.put(signal)
                self.assertFalse(self.control.poll(self.clock))
                self.assertTrue(self.clock.batch_wait)

    def test_incomplete_failed_or_malformed_signal_keeps_waiting(self):
        variants = []
        for value in (True, 1.0, 2):
            s = signal_for(self.ctx); s['schema_version'] = value; variants.append(s)
        s = signal_for(self.ctx); del s['issued_at_utc']; variants.append(s)
        s = signal_for(self.ctx); s['command'] = 'resume_after_daily_batch'; variants.append(s)
        s = signal_for(self.ctx); s['issued_at_utc'] = 'not-a-time'; variants.append(s)
        s = signal_for(self.ctx); s['behavior_end_offsets'] = {'0': 20.0, '1': 40}; variants.append(s)
        for s in variants:
            self.put(s)
            self.assertFalse(self.control.poll(self.clock))
        self.client.hset(self.control.signal_key, self.ctx['boundary_id'], '{"partial":')
        self.assertFalse(self.control.poll(self.clock))
        self.assertTrue(self.clock.batch_wait)

    def test_one_signal_resumes_once_and_retains_receipt_without_ttl(self):
        s = signal_for(self.ctx)
        self.assertEqual(publish_signal(self.client, s), 'published')
        self.assertEqual(publish_signal(self.client, s), 'already_published')
        self.assertTrue(self.control.poll(self.clock))
        self.assertFalse(self.clock.batch_wait)
        self.assertEqual(self.clock.speed, 10)
        before = self.client.hget(self.control.ack_key, self.ctx['boundary_id'])
        self.assertFalse(self.control.poll(self.clock))
        self.assertEqual(self.client.hget(self.control.ack_key, self.ctx['boundary_id']), before)
        receipt = json.loads(before)
        self.assertEqual((receipt['state'], receipt['logical_resume_count']), ('resumed', 1))
        self.assertEqual(self.client.ttl(self.control.ack_key), -1)
        self.assertEqual(self.client.ttl(self.control.signal_key), -1)

    def test_restart_after_resumed_can_finish_same_boundary_without_new_acceptance(self):
        self.put(signal_for(self.ctx))
        self.assertTrue(self.control.poll(self.clock))
        receipt = self.client.hget(self.control.ack_key, self.ctx['boundary_id'])
        restarted = RemoteBatchResume(self.client, self.ctx)
        self.assertTrue(restarted.poll(waiting(self.ctx)))
        self.assertEqual(self.client.hget(self.control.ack_key, self.ctx['boundary_id']), receipt)
        self.assertFalse(RemoteBatchResume(self.client, context(3)).poll(waiting(context(3))))

    def test_publisher_rejects_changed_result_without_overwriting(self):
        s = signal_for(self.ctx)
        publish_signal(self.client, s)
        changed = deepcopy(s)
        changed['issued_at_utc'] = '2026-12-09T00:01:00Z'
        with self.assertRaises(ValueError):
            publish_signal(self.client, changed)
        self.assertEqual(json.loads(self.client.hget(self.control.signal_key, self.ctx['boundary_id'])), s)

    def test_publisher_cannot_send_before_boundary_or_to_db1(self):
        self.client.hset('rec:clock:local-run', 'status', 'replaying')
        with self.assertRaises(ValueError):
            publish_signal(self.client, signal_for(self.ctx))
        other = fakeredis.FakeRedis(decode_responses=True, db=1)
        self.addCleanup(other.close)
        with self.assertRaises(ValueError):
            RemoteBatchResume(other, self.ctx)
        with self.assertRaises(ValueError):
            publish_signal(other, signal_for(self.ctx))

    def test_redis_unavailable_does_not_resume(self):
        with patch.object(self.client, 'hget', side_effect=redis.ConnectionError('injected disconnect')):
            with self.assertRaises(redis.ConnectionError):
                self.control.poll(self.clock)
        self.assertTrue(self.clock.batch_wait)

    def test_terminal_resume_cannot_bypass_remote_wait(self):
        with self.assertRaises(ValueError):
            self.clock.set_paused(False)
        self.assertTrue(self.clock.batch_wait)

    def test_restart_full_replay_at_saved_boundary_skips_pre_boundary_events(self):
        from reco.replay_parquet import replay
        from data06 import event_schema as fields
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'workload.parquet'
            source.write_bytes(b'test input identity; rows supplied by test iterator')
            positions = Mock(return_value={'0': 21, '1': 40})
            status = RedisReplayStatus(self.client, 'local-run', positions,
                                       interval=.01, boundary_delay=0,
                                       remote_resume=True, behavior_topic='local-actions')
            self.assertIsNone(status.prepare_remote_replay(source, 10, None, None))
            self.client.hset(status.resume_checkpoint_key,
                             mapping={'state': 'waiting', 'boundary': canonical(self.ctx)})
            from reco.replay_boundaries import record_boundary
            record_boundary(self.client, self.ctx, kind='day_boundary')
            self.put(signal_for(self.ctx))
            with self.assertRaisesRegex(RuntimeError, 'receiver crash'):
                self.control.poll(self.clock, after_accept=lambda: (_ for _ in ()).throw(RuntimeError('receiver crash')))
            rows = [{fields.EVENT_TIME: datetime.fromisoformat(at), 'event_id': event}
                    for at, event in [('2019-11-01T23:59:59+00:00', 'already-sent'),
                                      ('2019-11-02T00:00:00+00:00', 'after-boundary')]]
            emitted = []
            with patch('reco.replay_parquet.events_in_order', return_value=iter(rows)):
                self.assertEqual(replay(source, None, 10, sink=lambda row: emitted.append(row['event_id']),
                                        redis_status=status), 1)
            self.assertEqual(emitted, ['after-boundary'])
            positions.assert_called_once()  # Final record; restored boundary reuses saved offsets.
            receipt = json.loads(self.client.hget(self.control.ack_key, self.ctx['boundary_id']))
            self.assertEqual((receipt['state'], receipt['logical_resume_count']), ('resumed', 1))

    def test_restart_midday_or_with_changed_input_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'workload.parquet'; source.write_bytes(b'input')
            status = RedisReplayStatus(self.client, 'local-run', lambda: {},
                                       remote_resume=True, behavior_topic='local-actions')
            self.assertIsNone(status.prepare_remote_replay(source, 10, None, None))
            with self.assertRaisesRegex(RuntimeError, 'mid-day'):
                status.prepare_remote_replay(source, 10, None, None)
            with self.assertRaises(ValueError):
                status.prepare_remote_replay(source, 12, None, None)
            source.write_bytes(b'changed input')
            with self.assertRaises(ValueError):
                status.prepare_remote_replay(source, 10, None, None)

    def test_two_consecutive_boundaries_via_actual_status_waiter(self):
        status = RedisReplayStatus(self.client, 'local-run', lambda: {'0': 20, '1': 40},
                                   interval=.01, boundary_delay=0,
                                   remote_resume=True, behavior_topic='local-actions')
        status.clock = self.clock
        # The status publisher's normal writer lock is real Redis-emulated Lua.
        self.assertTrue(status.lock.acquire(blocking=False))
        self.addCleanup(status.lock.release)
        emitted = []
        for day in (2, 3):
            ctx = boundary_context('local-run', f'2019-11-{day:02d}T00:00:00Z',
                                   'local-actions', {'0': 20, '1': 40})
            clock = waiting(ctx)
            status.clock = clock
            at = datetime.fromisoformat(ctx['boundary_time_utc'].replace('Z', '+00:00')).timestamp()
            errors = []
            def run():
                try:
                    status.at_boundary(at)
                except BaseException as error:
                    errors.append(error)
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            deadline = time.monotonic() + 5
            while self.client.hget(status.key, 'boundary_id') != ctx['boundary_id']:
                if errors: raise errors[0]
                if time.monotonic() > deadline: self.fail('Boundary not advertised')
                time.sleep(.01)
            # Old signal stays in Redis and must not release the next boundary.
            self.assertTrue(worker.is_alive())
            self.assertTrue(clock.batch_wait)
            publish_signal(self.client, signal_for(ctx))
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            self.assertTrue(clock.emit_at(at, lambda: emitted.append(day)))
        self.assertEqual(emitted, [2, 3])
        self.assertEqual(self.client.hlen('rec:replay:resume_ack:local-run'), 2)


@unittest.skipUnless(fakeredis is not None, 'fakeredis[lua] is required for subprocess tests')
class RemoteResumeProcessTests(unittest.TestCase):
    def test_receiver_process_exit_and_restart_preserves_single_receipt(self):
        server = fakeredis.TcpFakeServer(('127.0.0.1', 0), server_version=(8, 2))
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host, port = server.server_address
        client = redis.Redis(host=host, port=port, db=0, decode_responses=True, socket_timeout=5)
        self.addCleanup(client.close)
        ctx = context()
        source = '''
import json,os,sys,redis
from reco.replay_parquet import ReplayClock
from reco.replay_resume import RemoteBatchResume
from datetime import datetime
ctx=json.loads(sys.argv[2]);at=datetime.fromisoformat(ctx['boundary_time_utc'].replace('Z','+00:00')).timestamp()
c=redis.Redis(host='127.0.0.1',port=int(sys.argv[1]),db=0,decode_responses=True,socket_timeout=5)
clock=ReplayClock(at,10,now=lambda:0);clock.remote_batch_control=True
clock.wait_at_boundary(at,at+86400);clock.allow_batch_resume()
kwargs={}
if sys.argv[3]=='after_accept':kwargs['after_accept']=lambda:os._exit(73)
if sys.argv[3]=='after_resume':kwargs['after_resume']=lambda:os._exit(74)
result=RemoteBatchResume(c,ctx).poll(clock,**kwargs)
print(json.dumps({'result':result,'waiting':clock.batch_wait}));c.close()
'''
        for phase, code in [('after_accept', 73), ('after_resume', 74)]:
            with self.subTest(phase=phase):
                client.flushdb()  # Dedicated in-process emulator only.
                advertise(client, ctx)
                publish_signal(client, signal_for(ctx))
                args = [sys.executable, '-c', source, str(port), canonical(ctx)]
                crashed = subprocess.run(args + [phase], capture_output=True, text=True, timeout=20)
                self.assertEqual(crashed.returncode, code, crashed.stderr)
                receipt_key = 'rec:replay:resume_ack:local-run'
                self.assertEqual(json.loads(client.hget(receipt_key, ctx['boundary_id']))['state'], 'accepted')
                resumed = subprocess.run(args + ['normal'], capture_output=True, text=True, timeout=20)
                self.assertEqual(resumed.returncode, 0, resumed.stderr)
                self.assertEqual(json.loads(resumed.stdout), {'result': True, 'waiting': False})
                self.assertEqual(client.hlen(receipt_key), 1)
                self.assertEqual(json.loads(client.hget(receipt_key, ctx['boundary_id']))['logical_resume_count'], 1)
                self.assertEqual(json.loads(client.hget(receipt_key, ctx['boundary_id']))['state'], 'resumed')


if __name__ == '__main__':
    unittest.main()
