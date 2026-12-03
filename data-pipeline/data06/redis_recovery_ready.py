"""Fail-closed Redis startup/recovery check against an external pinned manifest.

Run once before resuming writers, and again after every Redis server restart.
This module never stops writers or manufactures expected values from Redis.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

from redis_connection import connect_redis

READY_KEY = 'rec:redis:recovered'
READY_FIELDS = frozenset(('redis_run_id', 'checked_at', 'replay_run_id'))


def validate_manifest(manifest):
    if manifest.get('writers_paused') is not True:
        raise ValueError('Pause all Redis writers before verification')
    if manifest.get('db') not in (0, 1) or type(manifest['db']) is not int:
        raise ValueError('Explicit replay/live DB required')
    if not manifest.get('run_id') or not manifest.get('checkpoint'):
        raise ValueError('External replay ID and checkpoint are required')
    replay = manifest.get('replay_run_id')
    if 'replay_run_id' not in manifest or replay is not None and (
            not isinstance(replay, str) or replay != replay.strip()):
        raise ValueError('Explicit replay_run_id string or null is required')
    if manifest['db'] == 1 and replay:
        raise ValueError('DB1 is live traffic, not a replay run')
    if manifest['db'] == 1 and not (manifest.get('live_state_policy') == 'retain_saved_state'
                                   and manifest.get('live_snapshot_checked') is True):
        raise ValueError('DB1 retains saved state and is outside replay Delta rebuilding')
    if not manifest.get('redis_server_run_id'):
        raise ValueError('Bind the paused recovery boundary to the current Redis server run ID')
    versions = manifest.get('delta_versions', {})
    if (not isinstance(versions, dict) or manifest['db'] == 0 and not versions
            or any(type(v) is not int or v < 0 for v in versions.values())):
        raise ValueError('Pin all Delta input versions')
    boundary = manifest.get('behavior_boundary', {})
    if not boundary or any(not str(p).isdecimal() or type(o) is not int or o < 0 for p, o in boundary.items()):
        raise ValueError('Exclusive behavior offset boundary required')
    if not isinstance(manifest.get('expected'), dict):
        raise ValueError('Explicit Delta-derived expected keys required')
    empty_live = (manifest['db'] == 1 and manifest.get('live_state_policy') == 'retain_saved_state'
                  and manifest.get('live_snapshot_checked') is True)
    if not manifest['expected'] and not (empty_live or manifest.get('empty_snapshot_verified') is True
            and type(manifest.get('feature_history_rows')) is int and manifest['feature_history_rows'] == 0
            and all(value == 0 for value in boundary.values())):
        raise ValueError('Empty first boot requires a pinned empty Delta snapshot and zero input boundary')
    if manifest['db'] == 0 and not manifest.get('empty_snapshot_verified') and not manifest.get('batch_publication_manifest'):
        raise ValueError('External pinned batch publication manifest required')
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def latest_sessions(rows, *, run_id, version, boundary):
    """Choose latest committed session revision, never latest Redis/max observed."""
    result = {}
    for row in rows:
        if row['replay_run_id'] != run_id or row['feature_version'] != version:
            continue
        part, offset = row['behavior_partition'], row['behavior_offset']
        if str(part) not in boundary:
            raise ValueError('Feature partition absent from pinned boundary')
        if offset >= boundary[str(part)]:
            continue
        sid = row['session_id']
        if sid in result and result[sid]['behavior_partition'] != part:
            raise ValueError('One session changed Kafka partitions')
        previous = result.get(sid)
        if previous is None or offset > previous['behavior_offset']:
            result[sid] = row
        elif offset == previous['behavior_offset'] and row != previous:
            raise ValueError('Conflicting feature rows for the same revision')
    return result


def compare(client, expected):
    differences = []
    for key, entry in sorted(expected.items()):
        kind = entry['type']
        actual_type = client.type(key)
        if actual_type != kind:
            differences.append({'key': key, 'reason': 'missing' if actual_type == 'none' else 'type'})
            continue
        if kind == 'hash':
            actual = client.hgetall(key)
            if entry.get('subset'):
                actual = {field: actual.get(field) for field in entry['value']}
            for field in entry.get('json_fields', []):
                if actual.get(field) is not None:
                    actual[field] = json.loads(actual[field])
        elif kind == 'string':
            actual = client.get(key)
            if entry.get('user_state'):
                from user_state_storage import load_user_state
                actual = load_user_state(actual)
            elif entry.get('json'):
                actual = json.loads(actual)
        elif kind == 'list':
            actual = client.lrange(key, 0, -1)
            if entry.get('json_items'):
                actual = [json.loads(value) for value in actual]
        else:
            raise ValueError('Unsupported expected key type')
        expected_value = (json.loads(entry['value']) if kind == 'string' and
                          (entry.get('json') or entry.get('user_state')) else entry['value'])
        if kind == 'list' and entry.get('json_items'):
            expected_value = [json.loads(value) for value in expected_value]
        if kind == 'hash' and entry.get('json_fields'):
            expected_value = {field: json.loads(value) if field in entry['json_fields'] else value
                              for field, value in expected_value.items()}
        if actual != expected_value:
            differences.append({'key': key, 'reason': 'value'})
    return {'keys': len(expected), 'matched': len(expected)-len(differences),
            'match_pct': 100*(len(expected)-len(differences))/len(expected) if expected else 100,
            'differences': differences}


def verify_and_publish(client, manifest, ready_key=READY_KEY):
    fingerprint = validate_manifest(manifest)
    if ready_key != READY_KEY or ready_key in manifest['expected']:
        raise ValueError('The readiness key is fixed by the service contract')
    if client.connection_pool.connection_kwargs.get('db', 0) != manifest['db']:
        raise ValueError('Redis database differs from external recovery manifest')
    client.delete(ready_key)  # Never leave an old successful mark on a failed check.
    if not manifest['expected']:
        unexpected = sorted(set(client.scan_iter(match='rec:feat:*')) |
                            set(client.scan_iter(match='data06:*:user:*')))
        if unexpected:
            return {'ready': False, 'reason': 'nonempty_redis_for_empty_snapshot',
                    'differences': [{'key': key, 'reason': 'unexpected'} for key in unexpected]}
    with client.pipeline() as pipe:
        pipe.watch(ready_key, *manifest['expected'])
        identity = pipe.info('server')['run_id']
        if manifest['redis_server_run_id'] != identity:
            pipe.unwatch()
            return {'ready': False, 'reason': 'new_server_requires_fresh_boundary',
                    'redis_server_run_id': identity}
        checked = compare(pipe, manifest['expected'])
        if checked['differences']:
            pipe.unwatch()
            return {'ready': False, 'redis_server_run_id': identity, **checked}
        # Contract 19-4 section 4.1: only these three fields are shared with serving.
        # Recovery boundary/checkpoint/batch records remain in the external manifest.
        value = {'redis_run_id': identity, 'replay_run_id': manifest['replay_run_id'] or '',
                 'checked_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')}
        pipe.multi()
        pipe.hset(ready_key, mapping=value)
        pipe.execute()  # Restart/disconnect or a changed expected key cannot publish.
    return {'ready': True, 'redis_server_run_id': identity, 'manifest_sha256': fingerprint, **checked}


def is_ready(client, ready_key=READY_KEY, *, replay_run_id):
    # A persisted readiness marker belongs to the old server process after restart.
    with client.pipeline(transaction=True) as pipe:
        marker, info = pipe.hgetall(ready_key).info('server').execute()
    try:
        checked = datetime.fromisoformat(marker.get('checked_at', '').replace('Z', '+00:00'))
    except ValueError:
        return False
    return bool(READY_FIELDS <= marker.keys() and checked.utcoffset() is not None
                and checked.utcoffset().total_seconds() == 0
                and marker['replay_run_id'] == (replay_run_id or '')
                and marker['redis_run_id'] == info['run_id'])


def run_after_redis_recovery(client, operation, *, replay_run_id, poll_seconds=.25):
    """Keep the consumed Kafka batch in memory; never commit during Redis outage.

    After reconnect, wait for the external paused-boundary checker. Reapplying
    the same batch is safe because the existing Lua position CAS is unchanged.
    Kafka ownership/retention errors are deliberately not swallowed here.
    """
    while True:
        try:
            identity = client.info('server')['run_id']
            previous = getattr(client, '_data09_checked_server_run_id', None)
            if previous is not None and previous != identity and not is_ready(client, replay_run_id=replay_run_id):
                raise RedisConnectionError('Redis restarted; paused-boundary verification required')
            client._data09_checked_server_run_id = identity
            return operation()
        except (RedisConnectionError, RedisTimeoutError):
            print('DATA09_REDIS_RECOVERY_WAIT', flush=True)
        while True:
            try:
                if is_ready(client, replay_run_id=replay_run_id):
                    break
            except (RedisConnectionError, RedisTimeoutError):
                pass
            time.sleep(poll_seconds)


def verify_databases(clients, manifests):
    """Both DBs are independently checked; success in DB0 cannot approve DB1."""
    if {item['db'] for item in manifests} != {0, 1} or len(manifests) != 2:
        raise ValueError('One external verification manifest per DB (0 and 1) required')
    return {str(item['db']): verify_and_publish(clients[item['db']], item) for item in manifests}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest', type=Path, action='append', required=True,
                   help='Repeat for DB0 and DB1; manifests and expected values live outside Redis')
    p.add_argument('--redis-url')
    p.add_argument('--report', type=Path, required=True)
    p.add_argument('--watch', action='store_true', help='Keep the same clients; recheck after server restart')
    p.add_argument('--poll-seconds', type=float, default=1.0)
    args = p.parse_args()
    if args.poll_seconds <= 0:
        p.error('Poll interval must be positive')
    manifests = [json.loads(path.read_text(encoding='utf-8')) for path in args.manifest]
    for manifest in manifests:
        validate_manifest(manifest)
    if len(manifests) != 2 or {m['db'] for m in manifests} != {0, 1}:
        p.error('Supply exactly one manifest for each of DB0 and DB1')
    clients = {db: connect_redis(args.redis_url, db=db) for db in (0, 1)}
    checked_server = None
    try:
        while True:
            try:
                identity = clients[0].info('server')['run_id']
                if identity != checked_server:
                    # Reload externally pinned boundaries after the operator pauses
                    # writers. A mismatching/expired snapshot never grants readiness.
                    manifests = [json.loads(path.read_text(encoding='utf-8')) for path in args.manifest]
                    result = verify_databases(clients, manifests)
                    args.report.write_text(json.dumps(result, indent=2), encoding='utf-8')
                    print(json.dumps(result), flush=True)
                    if all(item['ready'] for item in result.values()):
                        checked_server = identity
                    if not args.watch:
                        return 0 if checked_server == identity else 1
            except (RedisConnectionError, RedisTimeoutError, OSError):
                checked_server = None
                if not args.watch:
                    raise
            if not args.watch:
                return 1
            time.sleep(args.poll_seconds)
    finally:
        for client in clients.values():
            client.close()


if __name__ == '__main__':
    raise SystemExit(main())
