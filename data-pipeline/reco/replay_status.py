"""Publish the replay clock and daily stop positions to replay Redis DB 0."""
import json
import threading
from datetime import datetime, timezone
from time import monotonic


CURRENT_KEY = 'rec:clock:current'
DAY_SECONDS = 86400


def prepare_replay_namespace(client, run_id):
    """With all writers stopped, clean before seeding, never after seeding."""
    previous = client.hget(CURRENT_KEY, 'last_run_id') or client.hget(CURRENT_KEY, 'replay_run_id')
    if previous != run_id:
        from redis_recovery_ready import READY_KEY
        client.delete(READY_KEY)
        patterns = ['rec:feat:session:*', 'rec:feat:current_session:*', 'rec:feat:user:*',
                    'rec:feat:browser:*', 'rec:feat:interest:v*', 'rec:feat:item:*']
        if previous:
            patterns += [f'data06:{previous}:user:*', f'data06:{previous}:batch:*']
        for pattern in patterns:
            for key in client.scan_iter(match=pattern, count=500):
                client.unlink(key)
        client.hset(CURRENT_KEY, mapping={'last_run_id': run_id, 'replay_run_id': run_id,
                                         'status': 'waiting_daily_batch'})


class RedisReplayStatus:
    def __init__(self, client, run_id, positions, *, interval=1.0, boundary_delay=6.0,
                 remote_resume=False, behavior_topic=None, no_day_pause=False, operator_control=False,
                 durable_progress=None):
        if int(client.connection_pool.connection_kwargs.get('db', 0)) != 0:
            raise ValueError('Replay status must use a connection fixed to Redis database 0')
        self.client = client
        self.run_id = run_id
        self.positions = positions
        self.durable_progress = durable_progress
        self.interval = interval
        self.boundary_delay = boundary_delay
        if no_day_pause and remote_resume:
            raise ValueError('Choose continuous day boundaries or operator remote resume')
        if no_day_pause and not behavior_topic:
            raise ValueError('Continuous day boundaries require a behavior topic')
        self.no_day_pause = no_day_pause
        self.operator_control_enabled = operator_control
        self.operator_control = None
        self.last_event_time = None
        self.emitted = 0
        if remote_resume and (not behavior_topic or interval <= 0):
            raise ValueError('Remote resume requires a behavior topic and positive poll interval')
        self.remote_resume = remote_resume
        self.behavior_topic = behavior_topic
        self.resume_checkpoint_key = f'rec:replay:resume_checkpoint:{run_id}'
        self.key = f'rec:clock:{run_id}'
        if self.key == CURRENT_KEY:
            raise ValueError('Replay run ID cannot be current')
        from reco.replay_redis import clock_lease_seconds
        self.lock = client.lock('rec:clock:writer', timeout=clock_lease_seconds(), thread_local=False)
        self.finished = threading.Event()
        self.error = None
        self.thread = None

    def assert_run_available(self):
        """Reject a reused run before reading/sending the source's first event."""
        ledger = f'rec:replay:boundaries:{self.run_id}'
        if not self.client.exists(ledger):
            return
        if self.durable_progress is not None:
            contract = self.durable_progress.get('contract', {})
            if (contract.get('execution_key') == self.run_id
                    and contract.get('action_topic') == self.behavior_topic):
                return
            raise ValueError('Durable Kafka progress belongs to another replay')
        if self.remote_resume:
            state = self.client.hgetall(self.resume_checkpoint_key)
            if state.get('state') == 'waiting':
                from reco.replay_resume import boundary_context
                saved = json.loads(state['boundary'])
                context = boundary_context(saved['replay_run_id'], saved['boundary_time_utc'],
                                           saved['behavior_topic'], saved['behavior_end_offsets'])
                previous = self.client.hget(ledger, context['boundary_time_utc'])
                if (saved == context and context['replay_run_id'] == self.run_id
                        and context['behavior_topic'] == self.behavior_topic and previous
                        and json.loads(previous).get('boundary_id') == context['boundary_id']):
                    return
        raise ValueError('Replay run already has boundary records; use a new run ID or a saved remote boundary')

    def prepare_remote_replay(self, source, speed, start, end):
        """Restart only from a durable, fully acknowledged daily stop.

        Arbitrary mid-day Parquet cursor recovery is not provided: fail closed
        rather than silently resending the beginning of the month.
        """
        from pathlib import Path
        from reco.replay_resume import canonical, boundary_context
        self.assert_run_available()
        path = Path(source).resolve()
        stat = path.stat()
        settings = dict(source=str(path), size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                                speed=float(speed), start=start.isoformat() if start else None,
                                end=end.isoformat() if end else None, behavior_topic=self.behavior_topic,
                                mode='operator_resume_at_boundary')
        if self.durable_progress is not None:
            settings['durable_transport'] = self.durable_progress['contract']
        config = canonical(settings)
        if self.client.hsetnx(self.resume_checkpoint_key, 'config', config):
            self.client.hset(self.resume_checkpoint_key, 'state', 'running')
            return None
        state = self.client.hgetall(self.resume_checkpoint_key)
        if state.get('config') != config:
            raise ValueError('Remote replay input/speed/range changed; use a new run ID')
        if state.get('state') != 'waiting' and self.durable_progress is not None:
            return None
        if state.get('state') != 'waiting':
            raise RuntimeError('Restart requires a saved daily boundary; mid-day source cursor recovery is not supported')
        saved = json.loads(state['boundary'])
        context = boundary_context(saved['replay_run_id'], saved['boundary_time_utc'],
                                   saved['behavior_topic'], saved['behavior_end_offsets'])
        if saved != context or context['replay_run_id'] != self.run_id or context['behavior_topic'] != self.behavior_topic:
            raise ValueError('Invalid saved remote replay boundary')
        return context

    def wait_remote_boundary(self, context):
        from reco.replay_resume import RemoteBatchResume, canonical
        from reco.replay_parquet import log
        self.client.hset(self.resume_checkpoint_key, mapping={'state': 'waiting', 'boundary': canonical(context)})
        self.publish(boundary=context['boundary_time_utc'], positions=context['behavior_end_offsets'])
        self.clock.allow_batch_resume()
        control = RemoteBatchResume(self.client, context, log=log)
        try:
            while not self.clock.stopped and self.clock.batch_wait:
                if control.poll(self.clock):
                    self.client.hset(self.resume_checkpoint_key, 'state', 'running')
                    self.publish()
                    break
                self.finished.wait(self.interval)
        except BaseException:
            self.clock.stop()
            raise

    def start(self, clock):
        self.clock = clock
        clock.remote_batch_control = self.remote_resume
        acquired = (self.lock.acquire(blocking=True, blocking_timeout=max(35.0, float(self.lock.timeout or 30) + 5))
                    if self.durable_progress is not None else self.lock.acquire(blocking=False))
        if not acquired:
            raise RuntimeError('A replay clock writer already owns Redis DB 0')
        try:
            # Recheck under the writer lock, closing the startup-check race.
            self.assert_run_available()
            self._initialize()
        except BaseException:
            self.lock.release()
            raise

    def _initialize(self):
        prepare_replay_namespace(self.client, self.run_id)
        if self.operator_control_enabled:
            from reco.replay_control import OperatorControl
            self.operator_control = OperatorControl(self.client, self.run_id)
            self.operator_control.restore(self.clock)
        self.publish()
        self.thread = threading.Thread(target=self.heartbeat, daemon=True)
        self.thread.start()

    def publish(self, *, boundary=None, positions=None):
        with self.clock.changed:
            self.lock.reacquire()
            status = self.clock.status()
            state = ('no_replay' if status['stopped'] else
                     'waiting_daily_batch' if self.clock.batch_wait else
                     'operator_paused' if status['paused'] else 'replaying')
            value = {'replay_run_id': self.run_id, 'status': state,
                     'replay_time_utc': status['replay_time'],
                     'updated_at_utc': datetime.now(timezone.utc).isoformat()}
            current = {**value, 'last_run_id': self.run_id}
            if state == 'no_replay':
                current['replay_run_id'] = ''
            with self.client.pipeline() as pipe:
                pipe.hset(self.key, mapping=value)
                pipe.hset(CURRENT_KEY, mapping=current)
                if boundary is not None:
                    boundary_fields = {'boundary_time_utc': boundary,
                                       'behavior_end_offsets': json.dumps(positions, sort_keys=True)}
                    if self.behavior_topic:
                        from reco.replay_resume import boundary_context
                        context = boundary_context(self.run_id, boundary, self.behavior_topic, positions)
                        boundary_fields.update(boundary_id=context['boundary_id'], behavior_topic=self.behavior_topic)
                    pipe.hset(self.key, mapping=boundary_fields)
                pipe.execute()

    def heartbeat(self):
        try:
            while not self.finished.wait(self.interval):
                with self.clock.changed:
                    self.clock._reanchor()
                    was_blocked = self.clock.transport_blocked
                    self.clock.transport_blocked = True
                    try:
                        self.lock.reacquire()
                        if self.operator_control is not None:
                            self.operator_control.poll(self.clock)
                        self.publish()
                    finally:
                        self.clock.wall_anchor = self.clock.now()
                        self.clock.transport_blocked = was_blocked
                        self.clock.changed.notify_all()
        except Exception as error:
            self.error = error
            self.clock.stop()

    def at_boundary(self, boundary):
        if self.no_day_pause:
            positions = self.positions()
            context = self.record_day(boundary, positions)
            self.publish(boundary=context['boundary_time_utc'], positions=positions)
            return
        if self.remote_resume:
            # Do not advertise the previous day's offsets while this day's
            # producer acknowledgements are still draining.
            self.client.hdel(self.key, 'boundary_time_utc', 'behavior_end_offsets',
                             'boundary_id', 'behavior_topic')
        self.publish()
        deadline = monotonic() + self.boundary_delay
        with self.clock.changed:
            while not self.clock.stopped and (remaining := deadline - monotonic()) > 0:
                self.clock.changed.wait(remaining)
            if self.clock.stopped:
                return
        positions = self.positions()
        at = datetime.fromtimestamp(boundary, timezone.utc).isoformat().replace('+00:00', 'Z')
        self.record_day(boundary, positions)
        if self.remote_resume:
            from reco.replay_resume import boundary_context
            self.wait_remote_boundary(boundary_context(self.run_id, at, self.behavior_topic, positions))
            return
        self.publish(boundary=at, positions=positions)
        self.clock.allow_batch_resume()
        self.clock.wait_for_batch_resume()

    def record_day(self, boundary, positions):
        from reco.replay_boundaries import record_boundary
        from reco.replay_resume import boundary_context
        from reco.replay_parquet import log
        at = datetime.fromtimestamp(boundary, timezone.utc).isoformat().replace('+00:00', 'Z')
        context = boundary_context(self.run_id, at, self.behavior_topic, positions)
        value = record_boundary(self.client, context, kind='day_boundary',
                                last_event_time=self.last_event_time, emitted=self.emitted)
        log(dict(stage='replay_boundary_recorded', **value))
        return context

    def record_final(self, boundary, reason, end_limit=None):
        from reco.replay_boundaries import record_boundary
        from reco.replay_resume import boundary_context
        from reco.replay_parquet import log
        positions = self.positions()  # Drain all acks before publishing the final cutoff.
        at = datetime.fromtimestamp(boundary, timezone.utc).isoformat().replace('+00:00', 'Z')
        value = record_boundary(self.client, boundary_context(self.run_id, at, self.behavior_topic, positions),
                                kind='final', last_event_time=self.last_event_time,
                                emitted=self.emitted, end_reason=reason,
                                end_limit=end_limit.isoformat().replace('+00:00', 'Z') if end_limit else None)
        log(dict(stage='replay_boundary_recorded', **value))

    def close(self):
        self.finished.set()
        if self.thread is not None:
            self.thread.join()
        self.clock.stop()
        try:
            if self.error is not None:
                raise self.error
            self.publish()
        finally:
            if self.lock.owned():
                self.lock.release()
