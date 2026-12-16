"""Read a frozen sample DB and measure one/two interest definitions on an EMPTY test Redis.

Never point --target at a shared server. This command refuses nonempty targets,
copies using DUMP/RESTORE, and never writes to --source.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import time

from redis import Redis


def kind(key):
    name = key.decode()
    if name.startswith('data06:') and ':user:' in name:
        return 'internal_user_state'
    if name.endswith(':interest7d'):
        return 'interest7d'
    if name.startswith('rec:feat:interest:'):
        return 'interest_pointer'
    if name.startswith('rec:clock:'):
        return 'clock'
    if ':current_session:' in name:
        return 'current_session'
    if name.endswith(':purchased'):
        return 'purchased'
    if ':session:' in name:
        suffix = name.rsplit(':', 1)[-1]
        return {'actions': 'session_actions', 'events': 'session_events', 'recent': 'session_recent'}.get(suffix, 'session_hash')
    return 'other'


def measurement(redis, empty_memory, scale):
    types = defaultdict(lambda: {'keys': 0, 'bytes': 0})
    keys = sorted(redis.scan_iter(count=1000))
    for start in range(0, len(keys), 1000):
        chunk = keys[start:start+1000]
        pipe = redis.pipeline(transaction=False)
        for key in chunk:
            pipe.memory_usage(key)
        for key, size in zip(chunk, pipe.execute(), strict=True):
            types[kind(key)]['keys'] += 1
            types[kind(key)]['bytes'] += size
    info = redis.info('memory')
    total = sum(row['bytes'] for row in types.values())
    return {'keys': len(keys), 'key_types': dict(types), 'key_memory_bytes': total,
        'used_memory': info['used_memory'], 'empty_server_used_memory': empty_memory,
        'used_memory_dataset_delta': info['used_memory']-empty_memory,
        'used_memory_rss': info['used_memory_rss'], 'used_memory_peak': info['used_memory_peak'],
        'fragmentation_ratio': info['mem_fragmentation_ratio'],
        'projected_keys_decimal_gb': total*scale/1e9,
        'projected_used_delta_decimal_gb': (info['used_memory']-empty_memory)*scale/1e9,
        'projected_rss_decimal_gb': info['used_memory_rss']*scale/1e9}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--source-db', type=int, default=4)
    parser.add_argument('--target-db', type=int, default=0)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    source = Redis.from_url(args.source, db=args.source_db)
    target = Redis.from_url(args.target, db=args.target_db)
    if source.info('server')['run_id'] == target.info('server')['run_id']:
        raise ValueError('TARGET_MUST_BE_A_DIFFERENT_DISPOSABLE_SERVER')
    if any(target.info('keyspace').values()):
        raise ValueError('TARGET_SERVER_MUST_BE_EMPTY')
    empty = target.info('memory')['used_memory']
    started = time.monotonic()
    keys = sorted(source.scan_iter(count=1000))
    users = sum(kind(key) == 'interest7d' for key in keys)
    states = sum(kind(key) == 'internal_user_state' for key in keys)
    # Short-lived 30-session fixture keys may have naturally expired since the
    # original measurement. Keep the historical-user and 7-day cohorts fixed.
    if users != 30401 or states != 87120 or not 125908 <= len(keys) <= 126058:
        raise ValueError('EXPECTED_FROZEN_DATA04_SAMPLE')
    scale = 1840000/users
    for start in range(0, len(keys), 500):
        chunk = keys[start:start+500]
        read = source.pipeline(transaction=False)
        for key in chunk:
            read.dump(key)
        write = target.pipeline(transaction=False)
        for key, raw in zip(chunk, read.execute(), strict=True):
            write.restore(key, 0, raw)
        write.execute()
    one = measurement(target, empty, scale)
    generation_counts = defaultdict(int)
    definitions_copied = 0
    source_definition = None
    for start in range(0, len(keys), 500):
        chunk = [key for key in keys[start:start+500] if kind(key) == 'interest7d']
        if not chunk:
            continue
        values = target.mget(chunk)
        pipe = target.pipeline(transaction=False)
        for key, raw in zip(chunk, values, strict=True):
            body = json.loads(raw)
            if len(body) != 1:
                raise ValueError('EXPECTED_ONE_INTEREST_DEFINITION')
            definition = next(iter(body))
            if source_definition is not None and definition != source_definition:
                raise ValueError('INCONSISTENT_INTEREST_DEFINITION')
            source_definition = definition
            generation_counts[len(body[definition])] += 1
            body[definition+'-budget-second'] = body[definition]
            definitions_copied += 1
            pipe.set(key, json.dumps(body, separators=(',', ':')))
        pipe.execute()
    if dict(generation_counts) != {2: users}:
        raise ValueError('EXPECTED_TWO_GENERATIONS_PER_DEFINITION')
    for key in keys:
        if kind(key) == 'interest_pointer':
            prefix = (':v'+source_definition).encode()
            target.restore(key.replace(prefix, prefix+b'-budget-second', 1), 0, source.dump(key))
    two = measurement(target, empty, scale)
    report = {'complete': True, 'source_db': args.source_db, 'source_keys': len(keys),
        'historical_user_states': states,
        'source_definition': source_definition,
        'expired_short_lived_keys_since_original_measurement': 126058-len(keys),
        'source_read_only': True, 'source_key_count_after': source.dbsize(), 'shared_redis_modified': False,
        'interest_users': users, 'population': 1840000, 'population_scale': scale,
        'generation_counts_per_definition': dict(generation_counts), 'second_definitions_copied': definitions_copied,
        'one_definition': one, 'two_definitions': two, 'seconds': round(time.monotonic()-started, 3),
        'scale_is_estimate_not_full_population_measurement': True,
        'two_definitions_have_same_payload_distribution': True,
        'missing_runtime_keys_and_replication_persistence_buffers_included': False}
    Path(args.output).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('complete', 'interest_users', 'seconds')}))
    source.close()
    target.close()


if __name__ == '__main__':
    main()
