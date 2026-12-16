"""Kill a Spark decision driver and resume its committed checkpoint in a new container."""
import json
import os
import subprocess
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import redis

from benchmark_refined import Workload, committed_at, offsets, wall_ms
from tool_kafka import acknowledged_producer, open_consumer, send_record, snapshot_records, topic_bounds
from verify_invalid_actions import run_stage
from verify_recent_actions import BOOTSTRAP, CODE, COMPOSE, OUTPUT
from verify_refined import compare_delta, compare_redis, markers, on_wire


def wait_for_commit(test, phase, process, expected):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f'{phase} driver exited with {process.returncode}')
        batches = test.progress('decision', phase)
        if batches and offsets(batches[-1]).get(test.actions) == expected:
            return batches
        time.sleep(.25)
    raise TimeoutError(f'{phase} driver did not reach {expected}')


def docker(*args):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, timeout=20).stdout.strip()


def driver_details(name, checkpoint):
    identity, started, mounts = docker('inspect', '--format', '{{.Id}} {{.State.StartedAt}} {{json .Mounts}}',
                                       name).split(' ', 2)
    state = next(m for m in json.loads(mounts) if m['Destination'] == '/state')
    commits = docker('exec', name, 'ls', '-1', checkpoint + '/commits').splitlines()
    return {'id': identity, 'name': name, 'started_at': started, 'state_volume': state['Name'],
            'checkpoint': checkpoint, 'commits': sorted(int(path) for path in commits if path.isdigit())}


def verify():
    out = OUTPUT / f'data08-{uuid4().hex[:8]}'
    out.mkdir(parents=True)
    print(out, flush=True)
    override = out / 'workspace-mount.json'
    override.write_text(json.dumps({'services': {'spark': {
        'volumes': [{ 'type': 'bind', 'source': CODE.as_posix(), 'target': '/opt/data06', 'read_only': True}]
    }}}), encoding='utf-8')
    env = {**os.environ, 'DATA06_KAFKA_PORT': '39440', 'DATA06_REDIS_PORT': '36606'}
    compose = COMPOSE + ['-f', str(override)]
    subprocess.run(compose + ['up', '-d', '--wait', 'kafka', 'redis'], env=env, check=True, timeout=120)
    test = Workload(out, 'driver', '2 seconds', 4, 28, compose=compose, environment=env, bootstrap=BOOTSTRAP,
                    decision_publisher='atomic', redis_direct=True)
    checkpoint = f'/state/split/{test.run_id}/decision-spark-checkpoint'
    with redis.Redis(host='127.0.0.1', port=36606, decode_responses=True, socket_timeout=5) as store:
        verify_replacement(test, checkpoint, store)


def verify_replacement(test, checkpoint, store):
    base = datetime(2019, 11, 17, 12, tzinfo=timezone.utc)
    source = f'{test.run_id}.csv.gz'
    raw, expected, accepted = {}, {}, []

    def event(seq, user, seconds, kind='view'):
        return {'event_id': f'{source}:{seq}', 'source': source, 'event_seq': seq, 'user_id': user,
                'event_time': base + timedelta(seconds=seconds), 'event_type': kind, 'product_id': 100 + seq}

    prefix = [event(i, 10 + i % 2, i) for i in range(4)]
    suffix = [(event(i, 10 + i % 2, i, ('cart', 'purchase', 'view')[i % 3]), 'accepted') for i in range(4, 28)]
    suffix = [(prefix[0], 'duplicate'), (prefix[1], 'duplicate'),
              (event(28, 10, -3), 'late'), (event(29, 11, -2), 'late'), *suffix]

    def publish(items):
        with acknowledged_producer(test.bootstrap) as producer:
            for row, status in items:
                wire = on_wire(row)
                ack = send_record(producer, test.actions, key=str(row['user_id']).encode(),
                                  value=json.dumps(wire).encode(), partition=row['user_id'] % 2, timeout=15)
                origin = ack.partition(), ack.offset()
                raw[origin], expected[origin] = wire, (row['event_id'], status)
                if status == 'accepted':
                    accepted.append(row)

    def end_offsets():
        return {str(partition): max(offset + 1 for p, offset in raw if p == partition) for partition in range(2)}

    sink_options = {'redis': ('--redis-direct-offsets', 'kafka')}
    with test.workers('persistent', stages=('redis', 'delta'), stage_options=sink_options) as (sinks, _):
        publish((row, 'accepted') for row in prefix)
        with test.workers('before', stages=('decision',)) as (first, _):
            prefix_end = end_offsets()
            prefix_progress = wait_for_commit(test, 'before', first['decision'], prefix_end)
            before = driver_details(f'{test.run_id}-before-decision', checkpoint)
            assert before['commits'] and before['commits'][-1] == prefix_progress[-1]['batch'], before
            killed_ms = wall_ms()
            docker('kill', '--signal', 'KILL', before['name'])
            assert first['decision'].wait(timeout=20) != 0
        publish(suffix)
        print(f'Killed {before["name"]}. Queued {len(suffix)} inputs before starting replacement.', flush=True)
        with test.workers('after', stages=('decision',)) as (second, _):
            progress = test.wait({**sinks, **second}, 'persistent', len(raw), decision_phase='after', timeout=240)
            after = driver_details(f'{test.run_id}-after-decision', checkpoint)
            assert before['id'] != after['id'] and before['state_volume'] == after['state_volume']
            assert before['checkpoint'] == after['checkpoint'] and set(before['commits']) <= set(after['commits'])
            decision = progress['decision']
            assert decision[0]['batch'] == before['commits'][-1] + 1 and offsets(decision[-1])[test.actions] == end_offsets()

    copies = {}
    with closing(open_consumer(test.bootstrap, committed=True)) as consumer:
        for record in snapshot_records(consumer, test.refined, topic_bounds(consumer, test.refined), timeout=20):
            row = json.loads(record.value())
            origin = row['origin_partition'], row['origin_offset']
            assert origin not in copies and (row['event_id'], row['status']) == expected[origin]
            copies[origin] = {'origin_partition': origin[0], 'origin_offset': origin[1],
                              'refined_partition': record.partition(), 'refined_offset': record.offset(),
                              'status': row['status'], 'event_id': row['event_id']}
    assert copies.keys() == expected.keys()

    counts = Counter(status for _, status in expected.values())
    assert compare_delta(run_stage(test, 'delta-inspect.log', 'inspect'), raw, copies) == counts
    users = compare_redis(store, test.run_id, accepted, copies)
    redis_log = (test.folder / f'{test.run_id}-persistent-redis.log').read_text(encoding='utf-8', errors='replace')
    writes = Counter(tuple(point[:2]) for batch in markers(redis_log, 'DATA06_REDIS_APPLIED ') for point in batch)
    assert writes == Counter(origin for origin, (_, status) in expected.items() if status == 'accepted')

    started_ms = round(datetime.fromisoformat(after['started_at'].replace('Z', '+00:00')).timestamp() * 1000)
    last_redis_ms = max(committed_at(progress['redis'], test.refined, r['refined_partition'], r['refined_offset'])
                        for r in copies.values())
    last_delta_ms = max(
        max(committed_at(progress['delta'], test.actions, *origin) for origin in raw),
        max(committed_at(progress['delta'], test.refined, r['refined_partition'], r['refined_offset'])
            for r in copies.values()))
    times = {'replacement_started': started_ms, 'first_decision_commit': decision[0]['committed_ms'],
             'decision_drained': decision[-1]['committed_ms'], 'redis_drained': last_redis_ms,
             'delta_drained': last_delta_ms}
    report = {'complete': True, 'run_id': test.run_id, 'partitions': 2,
              'spark_mode': 'local[2], same host, different driver containers', 'before_driver': before, 'after_driver': after,
              'killed_ms': killed_ms, 'seconds_from_kill': {k: round((v - killed_ms) / 1000, 3) for k, v in times.items()},
              'seconds_from_container_start': {k: round((v - started_ms) / 1000, 3) for k, v in times.items()
                                                if k not in ('replacement_started',)},
              'prefix_end_offsets': prefix_end, 'final_end_offsets': end_offsets(),
              'first_resumed_batch': decision[0]['batch'], 'prefix_records': len(prefix), 'backlog_records': len(suffix),
              'statuses': dict(counts), 'redis': {'users': users, 'applied': sum(writes.values()), 'missing': 0, 'duplicate': 0},
              'delta': {'raw': len(raw), 'refined': len(copies), 'missing': 0, 'duplicate': 0}}
    (test.folder / 'verification.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    verify()
