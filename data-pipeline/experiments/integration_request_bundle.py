"""Export and compare the same request from the existing 12/4 local integration check."""
import argparse
import csv
import io
import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from local_integration import ROOT, verify
from reco.core import FEATURES, Event, iso
from reco.data import ACTIONS
from reco.store import checksum
from reco.team_replay import load_policy


BASE = ROOT / 'data/week3-local-integration'


def json_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n'


def input_events(database, request):
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        rows = conn.execute('''SELECT * FROM events WHERE user_id = ?
                               AND (ts, source, row_no) <= (?, ?, ?) ORDER BY ts, source, row_no''',
                            (request.user, request.ts, request.source, request.row_no))
        events = [Event(*row) for row in rows]
    if not events or events[-1].event_id != request.event_id:
        raise ValueError('Request was not the last event in the exported prefix')
    actions = {code: name for name, code in ACTIONS.items()}
    return [{'event_id': event.event_id, 'source': event.source, 'event_seq': event.row_no,
             'event_time': iso(event.ts), 'event_type': actions[event.action], 'user_id': event.user,
             'product_id': event.item, 'category': event.category, 'brand': event.brand,
             'price': event.price, 'user_session': event.raw_session} for event in events]


def redis_snapshot(events, container, image):
    command = ['docker', 'run', '--rm', '-i', '--network', f'container:{container}',
               '--mount', f'type=bind,source={ROOT},target=/workspace,readonly',
               '-e', 'PYTHONPATH=/opt/data06-python:/opt/spark/python/lib/pyspark.zip:'
                     '/opt/spark/python/lib/py4j-0.10.9.9-src.zip', '--entrypoint', 'python3',
               image, '/workspace/experiments/integration_request_redis.py']
    result = subprocess.run(command, input=json_text(events), encoding='utf-8',
                            stdout=subprocess.PIPE, check=True)
    return json.loads(result.stdout)


def collect(args):
    original = json.loads((BASE / 'verification.json').read_text(encoding='utf-8'))
    candidates = io.StringIO(newline='')
    writer = csv.writer(candidates, lineterminator='\n')
    writer.writerow(['candidate_position', 'product_id', *FEATURES])
    request = None

    def capture(event, query):
        nonlocal request
        request = event
        for position, (product_id, features) in enumerate(zip(query['items'], query['features'], strict=True), 1):
            writer.writerow([position, product_id, *map(float, features)])

    result = verify(args.tables, args.events, args.cache, on_features=capture)
    if result != original:
        raise ValueError('The integration result differs from the existing 12/4 verification')
    events = input_events(args.events, request)
    redis = redis_snapshot(events, args.redis_container, args.spark_image)
    state = redis['after_request']['features']
    if (state['last_event_id'] != request.event_id or state['event_count'] != len(events)
            or f"{request.user}:{state['session_start_event_id']}" != request.session):
        raise ValueError('Redis request, event count or session differs from the replay')
    ranking = json.loads((ROOT / load_policy()['demo_model_config']).read_text(encoding='utf-8'))['ranking']
    report = {**result, 'input_event_count': len(events),
              'model_sha256': checksum(ROOT / ranking['model_file']),
              'redis_version': redis['redis_version'], 'redis_readback_matches': True}
    return {'input-events.json': json_text(events), 'redis-state.json': json_text(redis),
            'candidate-features.csv': candidates.getvalue(), 'verification.json': json_text(report)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tables', type=Path, default=ROOT / 'data/week3-training-tables')
    parser.add_argument('--events', type=Path, default=ROOT / 'data/events-through-dec-2pct.sqlite')
    parser.add_argument('--cache', type=Path, default=ROOT / 'artifacts-team-replay-local')
    parser.add_argument('--redis-container', required=True, help='Local Redis container with port 6379')
    parser.add_argument('--spark-image', default='mlo-data06-split-spark:latest')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--expected', type=Path, help='Compare all generated files to a previous bundle')
    args = parser.parse_args()
    files = collect(args)
    if args.expected:
        for name, value in files.items():
            if (args.expected / name).read_bytes() != value.encode('utf-8'):
                raise ValueError(f'Replay differs from reference bundle in {name}')
    args.output.mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        (args.output / name).write_bytes(value.encode('utf-8'))
    print(f"Wrote {len(files)} files to {args.output}")
    if args.expected:
        print(f'All {len(files)} files match {args.expected} byte for byte')


if __name__ == '__main__':
    main()
