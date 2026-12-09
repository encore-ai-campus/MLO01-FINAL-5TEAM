"""Durable, boundary-scoped resume receipts in replay Redis DB 0."""
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid

FIELDS = {'schema_version', 'command', 'request_id', 'replay_run_id',
          'boundary_time_utc', 'boundary_id', 'behavior_topic',
          'behavior_end_offsets', 'issued_at_utc'}

# One logical acceptance. Retries retain the original receipt, even if a
# process dies between acceptance and clearing its in-memory batch wait.
ACCEPT = """
if redis.call('HGET', KEYS[1], ARGV[1]) ~= ARGV[2] then return false end
local previous = redis.call('HGET', KEYS[2], ARGV[1])
if previous then return previous end
redis.call('HSET', KEYS[2], ARGV[1], ARGV[3])
return ARGV[3]
"""
FINISH = """
if redis.call('HGET', KEYS[1], ARGV[1]) ~= ARGV[2] then return false end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[3])
return ARGV[3]
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def timestamp(value):
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ValueError('Use UTC timestamps ending in Z')
    return datetime.fromisoformat(value[:-1] + '+00:00')


def boundary_context(run_id, boundary, topic, positions):
    if not isinstance(run_id, str) or not re.fullmatch('[a-z0-9-]+', run_id):
        raise ValueError('Invalid replay run ID')
    at = timestamp(boundary)
    if any((at.hour, at.minute, at.second, at.microsecond)):
        raise ValueError('Use a UTC midnight boundary')
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError('Missing behavior topic')
    if not isinstance(positions, dict) or not positions:
        raise ValueError('Missing exclusive behavior end offsets')
    for key, offset in positions.items():
        if (not isinstance(key, str) or not key.isdigit() or str(int(key)) != key
                or type(offset) is not int or offset < 0):
            raise ValueError('Invalid behavior end offset')
    context = dict(replay_run_id=run_id, boundary_time_utc=boundary,
                   behavior_topic=topic, behavior_end_offsets=dict(positions))
    context['boundary_id'] = hashlib.sha256(canonical(context).encode('utf-8')).hexdigest()
    return context


def request_id(boundary_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'team5-replay-resume:' + boundary_id))


def validate_signal(signal, context):
    if not isinstance(signal, dict) or set(signal) != FIELDS:
        raise ValueError('Invalid resume fields')
    if type(signal['schema_version']) is not int or signal['schema_version'] != 1:
        raise ValueError('Unsupported resume schema')
    if signal['command'] != 'resume_at_boundary':
        raise ValueError('Unsupported replay command')
    if any(signal[name] != value for name, value in context.items()):
        raise ValueError('Resume belongs to another run/boundary/position')
    # bool and float values compare equal to integers in Python; check types too.
    checked = boundary_context(signal['replay_run_id'], signal['boundary_time_utc'],
                               signal['behavior_topic'], signal['behavior_end_offsets'])
    if checked != context or signal['request_id'] != request_id(context['boundary_id']):
        raise ValueError('Invalid resume identity')
    timestamp(signal['issued_at_utc'])


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def publish_signal(client, signal):
    """Publish once; do not overwrite a conflicting batch result on retries."""
    if int(client.connection_pool.connection_kwargs.get('db', 0)) != 0:
        raise ValueError('Remote replay resume requires Redis DB 0')
    context = boundary_context(signal['replay_run_id'], signal['boundary_time_utc'],
                               signal['behavior_topic'], signal['behavior_end_offsets'])
    validate_signal(signal, context)
    status = client.hgetall('rec:clock:' + context['replay_run_id'])
    if (status.get('status') != 'waiting_daily_batch'
            or any(status.get(k) != context[k] for k in (
                'replay_run_id', 'boundary_time_utc', 'boundary_id', 'behavior_topic'))
            or json.loads(status.get('behavior_end_offsets', '{}')) != context['behavior_end_offsets']):
        raise ValueError('Replay is not waiting at this published boundary')
    key, field, body = 'rec:replay:resume:' + context['replay_run_id'], context['boundary_id'], canonical(signal)
    if client.hsetnx(key, field, body):
        return 'published'
    existing = client.hget(key, field)
    if existing is None or json.loads(existing) != signal:
        raise ValueError('A different resume signal already exists for this boundary')
    return 'already_published'


class RemoteBatchResume:
    def __init__(self, client, context, *, log=lambda message: None):
        if int(client.connection_pool.connection_kwargs.get('db', 0)) != 0:
            raise ValueError('Remote replay resume requires Redis DB 0')
        self.client, self.context, self.log = client, context, log
        run = context['replay_run_id']
        self.signal_key = f'rec:replay:resume:{run}'
        self.ack_key = f'rec:replay:resume_ack:{run}'
        self.last_rejection = None

    def poll(self, clock, *, after_accept=lambda: None, after_resume=lambda: None):
        with clock.changed:
            if clock.stopped or not clock.batch_wait or not clock.batch_recorded:
                return False
            field = self.context['boundary_id']
            raw = self.client.hget(self.signal_key, field)
            if raw is None:
                return False
            try:
                signal = json.loads(raw, object_pairs_hook=unique_object)
                validate_signal(signal, self.context)
            except (ValueError, TypeError, KeyError) as error:
                if raw != self.last_rejection:
                    self.log(dict(stage='resume_signal_rejected', reason=str(error), **self.context))
                    self.last_rejection = raw
                return False
            digest = hashlib.sha256(canonical(signal).encode('utf-8')).hexdigest()
            receipt = dict(schema_version=1, request_id=signal['request_id'], **self.context,
                           state='accepted', logical_resume_count=1, signal_sha256=digest,
                           recorded_at_utc=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                           reason='operator_resume_without_daily_batch_gate')
            accepted = self.client.eval(ACCEPT, 2, self.signal_key, self.ack_key, field, raw, canonical(receipt))
            if not accepted:
                return False
            previous = json.loads(accepted)
            if (previous.get('signal_sha256') != digest
                    or previous.get('state') not in ('accepted', 'resumed')
                    or previous.get('boundary_id') != field
                    or previous.get('request_id') != signal['request_id']):
                raise ValueError('Conflicting durable resume receipt')
            after_accept()
            # Reapplying this local operation after a crash is idempotent. An
            # accepted/resumed receipt must not strand a restarted waiter.
            clock.resume_daily_batch()
            after_resume()
            if previous['state'] != 'resumed':
                previous.update(state='resumed', recorded_at_utc=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'))
                if not self.client.eval(FINISH, 1, self.ack_key, field, accepted, canonical(previous)):
                    clock.stop()
                    raise RuntimeError('Resume receipt changed while completing')
            self.log(dict(stage='remote_batch_resumed', **previous))
            return True


if __name__ == '__main__':
    import argparse
    import os
    from data06.redis_connection import connect_redis

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--boundary-time-utc', required=True)
    parser.add_argument('--redis-url', default=os.getenv('REPLAY_REDIS_CLOCK_URL'))
    args = parser.parse_args()
    client = connect_redis(args.redis_url, db=0, decode_responses=True, socket_timeout=5)
    try:
        status = client.hgetall('rec:clock:' + args.run_id)
        if status.get('boundary_time_utc') != args.boundary_time_utc:
            raise ValueError('Replay is not waiting at the requested boundary')
        context = boundary_context(args.run_id, args.boundary_time_utc,
                                   status['behavior_topic'], json.loads(status['behavior_end_offsets']))
        if context['boundary_id'] != status.get('boundary_id'):
            raise ValueError('Published boundary identity changed')
        existing = client.hget('rec:replay:resume:' + args.run_id, context['boundary_id'])
        signal = (json.loads(existing, object_pairs_hook=unique_object) if existing else
                  dict(schema_version=1, command='resume_at_boundary', **context,
                       request_id=request_id(context['boundary_id']),
                       issued_at_utc=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')))
        result = publish_signal(client, signal)
        print(canonical(dict(status=result, request_id=signal['request_id'], boundary_id=signal['boundary_id'])))
    finally:
        client.close()
