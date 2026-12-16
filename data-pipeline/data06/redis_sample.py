"""Compare a set of Redis keys with expected values at a paused replay boundary."""

import argparse
import json
from pathlib import Path

from redis_connection import connect_redis


def compare_sample(client, expected):
    if not expected:
        raise ValueError('Provide at least one expected Redis key')
    mismatches = []
    for key, entry in expected.items():
        kind = entry['type']
        if kind not in ('string', 'hash', 'list'):
            raise ValueError(f'Unsupported expected Redis key type: {kind}')
        actual_type = client.type(key)
        if actual_type != kind:
            mismatches.append({'key': key, 'reason': 'missing' if actual_type == 'none' else 'type'})
            continue
        if kind == 'string':
            actual = client.get(key)
        elif kind == 'hash':
            actual = client.hgetall(key)
        else:
            actual = client.lrange(key, 0, -1)
        if actual != entry['value']:
            mismatches.append({'key': key, 'reason': 'value'})
    matched = len(expected) - len(mismatches)
    return {'sample_keys': len(expected), 'matched_keys': matched,
            'match_pct': 100 * matched / len(expected), 'mismatches': mismatches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('expected', type=Path)
    parser.add_argument('--redis-url')
    args = parser.parse_args()
    expected = json.loads(args.expected.read_text(encoding='utf-8'))
    with connect_redis(args.redis_url) as client:
        report = compare_sample(client, expected)
    print(json.dumps(report, indent=2))
    return int(bool(report['mismatches']))


if __name__ == '__main__':
    raise SystemExit(main())
