"""Run-scoped, durable operator pause/resume; never changes speed or source position."""
import argparse
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone

SUBMIT = r'''
local previous = redis.call('HGET', KEYS[2], ARGV[2])
if previous then
  if previous ~= ARGV[3] then return redis.error_reply('Request ID content changed') end
  return 'duplicate'
end
if redis.call('HGET', KEYS[1], 'replay_run_id') ~= ARGV[1] then
  return redis.error_reply('Requested replay is not active')
end
local status = redis.call('HGET', KEYS[1], 'status')
if status ~= 'replaying' and status ~= 'operator_paused' and status ~= 'waiting_daily_batch' then
  return redis.error_reply('Replay is not controllable')
end
redis.call('HSET', KEYS[2], ARGV[2], ARGV[3])
redis.call('RPUSH', KEYS[3], ARGV[2])
return 'queued'
'''

ACK = r'''
if redis.call('LINDEX', KEYS[1], 0) ~= ARGV[1] then return 0 end
redis.call('HSETNX', KEYS[2], ARGV[1], ARGV[2])
redis.call('HSET', KEYS[3], 'last_request_id', ARGV[1], 'last_command', ARGV[3])
redis.call('LPOP', KEYS[1])
return 1
'''


def keys(run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r'[a-z0-9-]+', run_id) or run_id == 'current':
        raise ValueError('Invalid replay run ID')
    base = 'rec:replay:operator:' + run_id
    return base + ':requests', base + ':queue', base + ':acks', base + ':state'


def submit(client, run_id, command, request_id):
    if command not in ('pause', 'resume'):
        raise ValueError('Only pause and resume are supported; speed is fixed')
    uuid.UUID(request_id)
    requests, queue, _, _ = keys(run_id)
    body = json.dumps({'run_id': run_id, 'command': command, 'request_id': request_id}, sort_keys=True)
    return client.eval(SUBMIT, 3, 'rec:clock:current', requests, queue, run_id, request_id, body)


class OperatorControl:
    def __init__(self, client, run_id):
        self.client = client
        self.run_id = run_id
        self.requests, self.queue, self.acks, self.state = keys(run_id)
        self.restored = False

    def restore(self, clock):
        """Restore this run's desired state before any source event can be sent."""
        if not self.restored:
            previous = self.client.hget(self.state, 'last_command')
            if previous == 'pause':
                clock.set_paused(True)
            elif previous == 'resume' and not clock.batch_wait:
                clock.set_paused(False)
            self.restored = True

    def poll(self, clock, after_apply=lambda: None):
        # No other run's state or clock may be modified, even by a stray queue entry.
        if self.client.hget('rec:clock:current', 'replay_run_id') != self.run_id:
            return None
        self.restore(clock)
        request_id = self.client.lindex(self.queue, 0)
        if not request_id:
            return None
        value = self.client.hget(self.requests, request_id)
        try:
            doc = json.loads(value)
            if doc != {'run_id': self.run_id, 'request_id': request_id, 'command': doc.get('command')}:
                raise ValueError('Invalid operator control envelope')
            if doc['command'] not in ('pause', 'resume'):
                raise ValueError('Unsupported operator command')
            if doc['command'] == 'resume' and clock.batch_wait:
                raise ValueError('Use the separate daily-boundary resume signal')
            clock.set_paused(doc['command'] == 'pause')
            after_apply()  # Crash injection: re-applying set_paused is idempotent.
            receipt = {'run_id': self.run_id, 'request_id': request_id,
                       'command': doc['command'], 'state': 'applied',
                       'logical_apply_count': 1, 'paused': clock.paused,
                       'recorded_at_utc': datetime.now(timezone.utc).isoformat()}
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            # Rejected requests do not change durable desired state.
            receipt = {'run_id': self.run_id, 'request_id': request_id,
                       'state': 'rejected', 'reason': str(error)}
            if self.client.lindex(self.queue, 0) == request_id:
                with self.client.pipeline() as pipe:
                    pipe.hsetnx(self.acks, request_id, json.dumps(receipt, sort_keys=True))
                    pipe.lpop(self.queue)
                    pipe.execute()
            return receipt
        self.client.eval(ACK, 3, self.queue, self.acks, self.state,
                         request_id, json.dumps(receipt, sort_keys=True), doc['command'])
        return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-id', required=True)
    p.add_argument('--command', required=True, choices=('pause', 'resume', 'status'))
    p.add_argument('--request-id', default=None)
    p.add_argument('--redis-url', default=os.getenv('REPLAY_REDIS_CLOCK_URL'))
    p.add_argument('--timeout-seconds', type=float, default=15)
    args = p.parse_args()
    if args.timeout_seconds <= 0:
        p.error('Timeout must be positive')
    from data06.redis_connection import connect_redis
    with connect_redis(args.redis_url, db=0, decode_responses=True, socket_timeout=5) as client:
        requests, queue, acks, state = keys(args.run_id)
        if args.command == 'status':
            print(json.dumps({'clock': client.hgetall('rec:clock:' + args.run_id),
                              'operator': client.hgetall(state), 'pending': client.llen(queue)}))
            return
        request_id = args.request_id or str(uuid.uuid4())
        submit(client, args.run_id, args.command, request_id)
        end = time.monotonic() + args.timeout_seconds
        while time.monotonic() < end:
            raw = client.hget(acks, request_id)
            if raw:
                receipt = json.loads(raw)
                print(json.dumps(receipt, sort_keys=True))
                if receipt['state'] != 'applied':
                    raise SystemExit(1)
                return
            time.sleep(.1)
        print(json.dumps({'run_id': args.run_id, 'request_id': request_id, 'state': 'pending',
                          'retry': 'Retry with the same request ID; do not submit a new command'}))
        raise SystemExit(2)


if __name__ == '__main__':
    main()
