"""Delete serving sessions only behind a fully applied decision-batch boundary.

The cutoff comes from Spark's persisted *prior-batch* watermark minus allowed
lateness. A generous wall-clock TTL is only the final memory safety bound.
"""
import json
import math
import os
from datetime import datetime, timezone

GAP_MS = 1_800_000
DEFAULT_SAFETY_TTL_SECONDS = 3600


def session_safety_ttl(args):
    """Two replay days by default, with at least one wall-clock hour of grace.

    Explicit seconds are wall-clock seconds. Bootstrap/recovery must use the
    same speed and override as the writer. A pause beyond this bound requires
    recovery; TTL never replaces the normal event-time cleanup boundary.
    """
    explicit = getattr(args, 'session_safety_ttl_seconds', None)
    if explicit is not None:
        if type(explicit) is not int or explicit < DEFAULT_SAFETY_TTL_SECONDS:
            raise ValueError('Session safety TTL must be at least 3600 wall-clock seconds')
        return explicit
    speed = getattr(args, 'replay_speed', None)
    if speed is None:
        speed = os.getenv('DATA06_REPLAY_SPEED') or 1
    if getattr(args, 'live_action_clock', False):
        speed = 1
    speed = float(speed)
    if not math.isfinite(speed) or speed <= 0:
        raise ValueError('Replay speed must be finite and positive')
    return max(DEFAULT_SAFETY_TTL_SECONDS, math.ceil(2 * 86400 / speed))


def batch_boundary(spark, checkpoint, batch_id, topic, allowed_lateness_seconds):
    from checkpoint_paths import checkpoint_child, checkpoint_text
    location = checkpoint_child(checkpoint_child(checkpoint, 'offsets'), str(batch_id))
    lines = checkpoint_text(spark, location).splitlines()
    metadata = json.loads(lines[1])
    sources = [json.loads(line) for line in lines[2:] if line and line != '-']
    offsets = next(source[topic] for source in sources if topic in source)
    return {'cutoff_ms': int(metadata['batchWatermarkMs']) - allowed_lateness_seconds * 1000,
            'origin_end_offsets': {str(partition): int(offset) for partition, offset in offsets.items()}}


def retain_sessions(client, run_id, events):
    """Register every accepted visit, and keep online state until safe cleanup."""
    from redis_contract import parse_time
    from refined import redis_message_key
    latest = {}
    for event in events:
        if event.status == 'accepted' and event.session_id:
            latest[event.session_id] = event
    with client.pipeline(transaction=True) as pipe:
        for event in latest.values():
            session = str(event.session_id)
            member = json.dumps([session, redis_message_key(event)], separators=(',', ':'))
            last_ms = int(parse_time(event.event_time).timestamp() * 1000)
            pipe.zadd(f'data06:{run_id}:session_gc', {member: last_ms + GAP_MS}, gt=True)
            # The atomic state writer already extended the safety TTL. The GC
            # index must not remove that TTL or refresh it on duplicate replay.
        pipe.execute()


def applied_boundary(client, run_id, records):
    """Advance original positions only after all feature/position writes succeed."""
    key = f'data06:{run_id}:session_gc_applied'
    script = client.register_script('''
local old = redis.call('HGET', KEYS[1], ARGV[1])
if not old or #old < #ARGV[2] or (#old == #ARGV[2] and old < ARGV[2]) then
    redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
end
''')
    positions = {}
    for row in records:
        partition = str(row['origin_partition'])
        positions[partition] = max(positions.get(partition, 0), row['origin_offset'] + 1)
    with client.pipeline(transaction=True) as pipe:
        for partition, offset in positions.items():
            script(keys=[key], args=[partition, str(offset)], client=pipe)
        pipe.execute()


def rebuild_index(client, run_id, users):
    from redis_contract import parse_time
    index = {}
    for identity, state in users.items():
        for row in state.get('history', []):
            member = json.dumps([row['session_start_event_id'], str(identity)], separators=(',', ':'))
            score = int(parse_time(row['event_time']).timestamp() * 1000) + GAP_MS
            index[member] = max(index.get(member, score), score)
    with client.pipeline(transaction=True) as pipe:
        pipe.delete(f'data06:{run_id}:session_gc', f'data06:{run_id}:session_gc_applied')
        if index:
            pipe.zadd(f'data06:{run_id}:session_gc', index)
        pipe.execute()


DELETE_SESSION = '''
local key = KEYS[1]
if redis.call('HGET', 'data06:live:verification_session', 'member') == ARGV[3] and
   redis.call('HGET', 'data06:live:verification_session', 'run') == ARGV[1] then return 0 end
local owner = redis.call('HGET', key, 'run_id')
if not owner then
    if redis.call('HGET', KEYS[2], 'session_id') == ARGV[2] then redis.call('DEL', KEYS[2]) end
    redis.call('ZREM', KEYS[3], ARGV[3]); return 0
end
if owner ~= ARGV[1] then return 0 end
redis.call('DEL', key, key .. ':actions', key .. ':recent', key .. ':events')
if redis.call('HGET', KEYS[2], 'session_id') == ARGV[2] then redis.call('DEL', KEYS[2]) end
redis.call('ZREM', KEYS[3], ARGV[3])
return 1
'''


def cleanup_sessions(client, run_id, boundary):
    if not boundary or type(boundary.get('cutoff_ms')) is not int:
        return 0
    ends = boundary.get('origin_end_offsets')
    if not isinstance(ends, dict) or not ends or any(type(v) is not int or v < 0 for v in ends.values()):
        raise ValueError('Session cleanup requires pinned original end offsets')
    applied = client.hgetall(f'data06:{run_id}:session_gc_applied')
    if any(int(applied.get(str(p), 0)) < end for p, end in ends.items()):
        return 0
    cutoff = boundary['cutoff_ms']
    index = f'data06:{run_id}:session_gc'
    # Strict > last accepted +30 minutes: equality retains the visit.
    members = client.zrangebyscore(index, '-inf', '(' + str(cutoff), start=0, num=1000)
    remove = client.register_script(DELETE_SESSION)
    removed = 0
    for member in members:
        session, identity = json.loads(member)
        removed += remove(keys=['rec:feat:session:' + session,
            'rec:feat:current_session:' + identity, index], args=[run_id, session, member])
    return removed
