"""Convert only this run's internal states and interest payloads before worker rollback.

Dry-run by default. Stop all writers and retain the new readers until an apply
finishes successfully. Pointer keys, revisions, positions and TTLs are preserved.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re

from online_features.interest_storage import decode_items
from redis_connection import connect_redis
from user_state_storage import dump_user_state, load_user_state


def legacy_value(raw, internal):
    if internal:
        logical = load_user_state(raw)
        after = dump_user_state(logical, storage_format='legacy')
        if load_user_state(after) != logical:
            raise ValueError('User state conversion changed the logical value')
        return after, logical
    versions = json.loads(raw)
    if not isinstance(versions, dict):
        raise ValueError('Interest versions must be an object')
    logical = {}
    for version, slots in versions.items():
        if not isinstance(slots, dict):
            raise ValueError('Interest generations must be an object')
        logical[version] = {generation: decode_items(items) for generation, items in slots.items()}
    return json.dumps(logical, sort_keys=True, separators=(',', ':')), logical


def _digest(digest, key, value):
    digest.update(json.dumps([key, value], sort_keys=True, separators=(',', ':')).encode('utf-8'))
    digest.update(b'\n')


def rewrite(client, run_id, *, apply=False, writers_stopped=False):
    if not isinstance(run_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', run_id):
        raise ValueError('An explicit safe run ID is required')
    if apply and not writers_stopped:
        raise ValueError('Stop all writers before applying a rollback conversion')
    prefix = f'data06:{run_id}:user:'
    keys = sorted(set(client.scan_iter(match=prefix+'*', count=500)) |
                  set(client.scan_iter(match='rec:feat:user:*:interest7d', count=500)))
    before = hashlib.sha256()
    # Validate every payload before the first write, so corrupt encodings cannot
    # trigger a partially applied migration merely because of scan order.
    changed = 0
    for key in keys:
        raw = client.get(key)
        if raw is None:
            raise ValueError('A key vanished during preflight; leave old workers stopped')
        after, logical = legacy_value(raw, key.startswith(prefix))
        _digest(before, key, logical)
        changed += json.loads(raw) != json.loads(after)
    if not apply:
        return {'complete': True, 'applied': False, 'keys': len(keys), 'planned_changes': changed,
                'logical_sha256': before.hexdigest(), 'redis_writes': 0}
    after_digest = hashlib.sha256()
    rewritten = 0
    for key in keys:
        with client.pipeline() as pipe:
            pipe.watch(key)
            raw, ttl = pipe.get(key), pipe.pttl(key)
            if raw is None:
                raise ValueError('A key vanished; leave old workers stopped and retry with the new reader')
            after, logical = legacy_value(raw, key.startswith(prefix))
            if json.loads(raw) != json.loads(after):
                pipe.multi()
                pipe.set(key, after, keepttl=True)
                pipe.execute()
                rewritten += 1
            else:
                pipe.unwatch()
        now_ttl = client.pttl(key)
        if not (ttl == now_ttl == -1 or ttl >= 0 and 0 <= now_ttl <= ttl):
            raise RuntimeError('TTL changed; leave old workers stopped')
        _, restored = legacy_value(client.get(key), key.startswith(prefix))
        if restored != logical:
            raise RuntimeError('Readback differs; leave old workers stopped')
        _digest(after_digest, key, restored)
    if before.digest() != after_digest.digest():
        raise RuntimeError('Logical snapshot changed; leave old workers stopped')
    return {'complete': True, 'applied': True, 'keys': len(keys), 'changed': rewritten,
        'logical_sha256': before.hexdigest(), 'readback_sha256': after_digest.hexdigest(),
        'logical_differences': 0, 'ttl_violations': 0, 'keys_deleted': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--redis-url')
    parser.add_argument('--db', type=int, choices=(0, 1), default=0)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    with connect_redis(args.redis_url, db=args.db, decode_responses=True) as client:
        result = rewrite(client, args.run_id, apply=args.apply, writers_stopped=args.writers_stopped)
    result.update(run_id=args.run_id, db=args.db)
    if args.report:
        args.report.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
