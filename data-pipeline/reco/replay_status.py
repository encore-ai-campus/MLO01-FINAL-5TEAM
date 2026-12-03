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
    def __init__(self, client, run_id, positions, *, interval=1.0, boundary_delay=6.0):
        if int(client.connection_pool.connection_kwargs.get('db', 0)) != 0:
            raise ValueError('Replay status must use a connection fixed to Redis database 0')
        self.client = client
        self.run_id = run_id
        self.positions = positions
        self.interval = interval
        self.boundary_delay = boundary_delay
        self.key = f'rec:clock:{run_id}'
        if self.key == CURRENT_KEY:
            raise ValueError('Replay run ID cannot be current')
        self.lock = client.lock('rec:clock:writer', timeout=30, thread_local=False)
        self.finished = threading.Event()
        self.error = None
        self.thread = None

    def start(self, clock):
        self.clock = clock
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('A replay clock writer already owns Redis DB 0')
        try:
            self._initialize()
        except BaseException:
            self.lock.release()
            raise

    def _initialize(self):
        prepare_replay_namespace(self.client, self.run_id)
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
                    pipe.hset(self.key, mapping={'boundary_time_utc': boundary,
                                                  'behavior_end_offsets': json.dumps(positions, sort_keys=True)})
                pipe.execute()

    def heartbeat(self):
        try:
            while not self.finished.wait(self.interval):
                self.publish()
        except Exception as error:
            self.error = error
            self.clock.stop()

    def at_boundary(self, boundary):
        self.publish()
        deadline = monotonic() + self.boundary_delay
        with self.clock.changed:
            while not self.clock.stopped and (remaining := deadline - monotonic()) > 0:
                self.clock.changed.wait(remaining)
            if self.clock.stopped:
                return
        positions = self.positions()
        at = datetime.fromtimestamp(boundary, timezone.utc).isoformat()
        self.publish(boundary=at, positions=positions)
        self.clock.allow_batch_resume()
        self.clock.wait_for_batch_resume()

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
