"""Verify Redis bootstrap, live replay and Delta restore on the fixed November request."""
import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import redis
from confluent_kafka.admin import NewTopic

from local_integration import ROOT, verify

sys.path.insert(0, str(ROOT / 'data06'))
from benchmark_refined import BOOTSTRAP, COMPOSE, ENVIRONMENT, read_topic
from user_state_storage import load_user_state
from redis_contract import run_prefix, user_key
from tool_kafka import acknowledged_producer, create_topics, send_record
from verify_recovery import expected_batch_history


BASE = ROOT / 'data/week3-local-integration'
BATCH_HISTORY = ROOT / 'data/week3-bootstrap-state/run-02/batch_history'


def run(output, batch_history):
    run_id = 'redis-contract-' + uuid4().hex[:10]
    folder = (output / run_id).resolve()
    folder.mkdir(parents=True)
    print(f'Reports and logs: {folder}', flush=True)
    events = json.loads((BASE / 'fixed-request/input-events.json').read_text(encoding='utf-8'))
    request = events[-1]
    replay_time = request['event_time']
    rows = [{**event, 'event_time': datetime.fromisoformat(event['event_time'])} for event in events]
    pq.write_table(pa.Table.from_pylist(rows), folder / 'events.parquet')

    def docker(label, *args):
        print(label, flush=True)
        path = folder / f'{label}.log'
        with path.open('wb') as log:
            result = subprocess.run(COMPOSE + list(args), cwd=ROOT, env=ENVIRONMENT,
                                    stdout=log, stderr=subprocess.STDOUT, timeout=240)
        if result.returncode:
            raise RuntimeError(f'{label}: {path.read_text(encoding="utf-8", errors="replace")[-3500:]}')

    def spark(label, replay_id, *args):
        docker(label, 'run', '--no-deps', '--rm', '-v', f'{folder}:/handoff', '-v',
               f'{batch_history.resolve()}:/batch-history:ro', 'spark', '--run-id', replay_id, *args)

    def stage(label, replay_id, name):
        spark(label, replay_id, '--stage', name, '--topic', replay_id + '-actions',
              '--refined-topic', replay_id + '-refined')

    def publish(replay_id, rows):
        create_topics(BOOTSTRAP, [NewTopic(replay_id + suffix, 2, 1) for suffix in ('-actions', '-refined')])
        with acknowledged_producer(BOOTSTRAP) as producer:
            for event in rows:
                wire = {**event, 'category_code': event['category'], 'category_id': None}
                send_record(producer, replay_id + '-actions', key=str(event['user_id']).encode(),
                              value=json.dumps(wire).encode(), timeout=20)

    def snapshot(client, replay_id):
        prefix = run_prefix(replay_id)
        return {key.removeprefix(prefix): load_user_state(client.get(key))
                for key in sorted(client.scan_iter(match=prefix + '*'))}

    docker('00-services', 'up', '-d', '--wait', 'kafka', 'redis')
    fixed_key = f"user:{request['user_id']}"
    cold_run = run_id + '-cold'
    with redis.Redis(host='127.0.0.1', port=int(ENVIRONMENT['DATA06_REDIS_PORT']),
                     decode_responses=True, socket_timeout=5) as client:
        spark('01-bootstrap', run_id, '--bootstrap-input', '/handoff/events.parquet', '--start', replay_time,
              '--batch-history', '/batch-history')
        initial = snapshot(client, run_id)
        assert initial[fixed_key]['features']['event_count'] == len(events) - 1
        assert initial[fixed_key]['features']['last_event_id'] == events[-2]['event_id']
        assert all(initial[fixed_key][name] is None for name in ('origin_partition', 'origin_offset', 'refined_offset'))
        assert {key: value for key, value in initial.items() if key.startswith('batch:')} == (
            expected_batch_history(batch_history, replay_time))
        publish(run_id, [request])
        stage('02-decision', run_id, 'decision')
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(stage, label, run_id, name)
                     for label, name in (('03-live-redis', 'redis'), ('04-live-delta', 'delta'))]
            for task in tasks:
                task.result()
        before = snapshot(client, run_id)
        assert initial.keys() == before.keys()
        assert before[fixed_key]['features']['event_count'] == len(events)
        assert before[fixed_key]['features']['last_event_id'] == request['event_id']
        assert before[fixed_key]['purchases'] == initial[fixed_key]['purchases']
        assert before[fixed_key]['features']['carted_product_ids'] == [request['product_id']]
        assert all(initial[key] == before[key] for key in initial if key != fixed_key)
        refined_topic = run_id + '-refined'
        boundary = {'0': 0, '1': 0}
        accepted, = read_topic(refined_topic)
        assert accepted[3]['status'] == 'accepted' and accepted[3]['event_id'] == request['event_id']
        boundary[str(accepted[0])] = accepted[1] + 1
        keys = list(client.scan_iter(match=run_prefix(run_id) + '*'))
        assert client.delete(*keys) == len(keys) and not snapshot(client, run_id)
        spark('05-recover', run_id, '--recover-redis', '/handoff/recovery.json', '--refined-topic', refined_topic,
              '--boundary', json.dumps(boundary), '--redis-url', 'redis://redis:6379/0',
              '--batch-history', '/batch-history', '--replay-time', replay_time)
        after = snapshot(client, run_id)
        assert before == after

        publish(cold_run, events)
        stage('06-full-decision', cold_run, 'decision')
        stage('07-full-redis', cold_run, 'redis')
        full = load_user_state(client.get(user_key(cold_run, request['user_id'])))
        offsets = {'origin_partition', 'origin_offset', 'refined_offset'}
        assert {key: value for key, value in full.items() if key not in offsets} == (
            {key: value for key, value in after[fixed_key].items() if key not in offsets})

    reference = json.loads((BASE / 'verification.json').read_text(encoding='utf-8'))
    captured = {}
    for name, payload in (('replay', before[fixed_key]), ('recovered', after[fixed_key])):
        def capture(_event, query):
            captured[name] = {'candidate_ids': query['items'], 'features': query['features'].tolist()}

        result = verify(ROOT / 'data/week3-training-tables', ROOT / 'data/events-through-dec-2pct.sqlite',
                        ROOT / 'artifacts-team-replay-local', on_features=capture, user_context=payload)
        assert result == reference
    assert captured['replay'] == captured['recovered']
    for name, value in (('redis-states', {'initial': initial, 'replay': before, 'recovered': after, 'full_replay': full}),
                        ('candidate-features', captured['recovered']),
                        ('verification', {'request': request['event_id'], 'pre_replay_events': len(events) - 1,
                         'kafka_request_events': 1, 'redis_keys_compared': len(before),
                         'batch_keys_compared': len(before) - 1, 'redis_fields_match': before == after,
                         'full_replay_user_state_matches_except_offsets': True,
                         'feature_values_compared': result['feature_values_compared'], 'feature_mismatches': 0,
                         'candidate_count': result['serving']['candidate_count'],
                         'recommended_item_ids': result['serving']['recommended_item_ids']})):
        (folder / f'{name}.json').write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    print(f'Complete: {folder / "verification.json"}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'data/redis-contract')
    parser.add_argument('--batch-history', type=Path, default=BATCH_HISTORY)
    args = parser.parse_args()
    run(args.output, args.batch_history)
