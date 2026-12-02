"""Exercise the real Kafka direct Redis worker and inspect its state across failures."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import redis
from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import NewTopic

import redis_kafka
from recent_actions import ConversionRequests
from refined import main as worker_main
from tool_kafka import acknowledged_producer, create_topics, read_snapshot, send_record


KAFKA = os.getenv('VERIFY_KAFKA', 'kafka-1:9092,kafka-2:9092,kafka-3:9092')
REDIS = os.getenv('VERIFY_REDIS', 'redis://data01-failures-redis:6379/0')
USER = 16701
DAY_KEY = f'rec:feat:user:{USER}:interest_day:2019-11-17'
PURCHASE_KEY = f'rec:feat:user:{USER}:purchased'
LUA_FAILURES = {
    'partial-user': '    for index, value in pairs(purchases) do\n',
    'after-user': "    redis.call('HSET', KEYS[2], 'run_id',",
    'partial-session': "    redis.call('HSET', KEYS[4], 'session_id',",
}


def worker(failure, target, args):
    if failure in LUA_FAILURES:
        original = redis_kafka.REDIS_APPLY
        anchor = LUA_FAILURES[failure]
        assert original.count(anchor) == 1
        offset = int(target)
        injection = f"    if ARGV[1] == '0' and ARGV[2] == '{offset}' then return redis.error_reply('INJECTED_{failure}') end\n"
        redis_kafka.REDIS_APPLY = original.replace(anchor, injection + anchor)
    if failure == 'after-publish':
        publish = ConversionRequests.publish

        def crash_after_publish(self, run, event, session, actions):
            confirmed = publish(self, run, event, session, actions)
            if confirmed and event.event_id == target:
                print('INJECTED_after-publish', flush=True)
                os._exit(91)
            return confirmed

        ConversionRequests.publish = crash_after_publish
    if failure == 'after-redis':
        apply = redis_kafka.apply_redis_pipeline

        def crash_after_redis(client, script, run, events, publish_latency, requests=None):
            def observed(event, *timing):
                if event.event_id == target:
                    print('INJECTED_after-redis', flush=True)
                    os._exit(92)
                publish_latency(event, *timing)

            return apply(client, script, run, events, observed, requests=requests)

        redis_kafka.apply_redis_pipeline = crash_after_redis
    sys.argv = [sys.argv[0], *args]
    worker_main()


def positions(topic, run):
    with closing(Consumer({'bootstrap.servers': KAFKA, 'group.id': run + '-redis-group',
                           'enable.auto.commit': False})) as consumer:
        return {str(item.partition): item.offset for item in consumer.committed(
            [TopicPartition(topic, i) for i in range(2)], timeout=10)}


def event(run, browser, partition, offset, kind, product, second, identifier=None, session=None):
    identifier = identifier or 'web:' + str(uuid4())
    at = f'2019-11-17T00:00:{second:02d}.000Z'
    return dict(run_id=run, replay_run_id=run, source='web', event_id=identifier, event_time=at,
                event_time_utc=at, replay_time_utc=at, raw_session_id=browser, user_id=USER,
                session_id=session or identifier, event_type=kind, product_id=product, sequence=offset + 1,
                status='accepted', origin_partition=partition, origin_offset=offset,
                origin_broker_ms=int(time.time() * 1000), decision_ms=int(time.time() * 1000))


def snapshot(client, rows):
    day = client.hgetall(DAY_KEY)
    purchases = client.hgetall(PURCHASE_KEY)
    browsers = sorted({row['raw_session_id'] for row in rows})
    sessions = sorted({row['session_id'] for row in rows})
    counters = json.loads(day.get('state', '{}')).get('products', {})
    return {'views': {product: sum(item['views'] for item in values.values())
                      for product, values in counters.items()},
            'interest_by_session': counters, 'day_positions': {k: v for k, v in day.items() if k.startswith('pos:')},
            'day_revision': int(day.get('revision', 0)), 'purchase_items': json.loads(purchases.get('items', '{}')),
            'purchase_positions': json.loads(purchases.get('last_positions', '{}')),
            'current': {k: client.hgetall(f'rec:feat:current_session:{k}') for k in browsers},
            'sessions': {k: client.hgetall(f'rec:feat:session:{k}') for k in sessions},
            'session_events': {k: [json.loads(row) for row in client.lrange(
                f'rec:feat:session:{k}:events', 0, -1)] for k in sessions},
            'browser_purchases': {k: json.loads(client.hget(
                f'rec:feat:browser:{k}:purchased', 'items') or '{}') for k in browsers}}


def requests(topic):
    return [json.loads(row.value()) for row in read_snapshot(KAFKA, topic, timeout=15)]


def verify_case(output, client, failure):
    run = f'fail167-{uuid4().hex[:8]}'
    refined, predicted = run + '-refined', run + '-prediction'
    replicas = int(os.getenv('VERIFY_REPLICATION_FACTOR', '3'))
    settings = {'min.insync.replicas': '2' if replicas >= 3 else '1',
                'message.timestamp.type': 'LogAppendTime'}
    create_topics(KAFKA, [NewTopic(refined, 2, replicas, config=settings),
                          NewTopic(predicted, 1, replicas, config=settings)])
    first, second = ('web-' + str(uuid4()) for _ in range(2))
    purchase = event(run, first, 0, 0, 'purchase', 101, 1)
    after_purchase = event(run, first, 0, 1, 'view', 102, 2, session=purchase['session_id'])
    eligible = event(run, second, 1, 0, 'view', 102, 3)
    rows = [purchase, after_purchase, eligible]
    with acknowledged_producer(KAFKA) as producer:
        for row in rows:
            msg = dict(row, source_file=None, source_row=None, event_seq=None)
            send_record(producer, refined, key=row['raw_session_id'].encode(), value=json.dumps(msg).encode(),
                        partition=row['origin_partition'], timeout=20)
    target = (0 if failure == 'partial-user' else 1) if failure in LUA_FAILURES else eligible['event_id']
    args = ['--stage', 'redis', '--run-id', run, '--topic', run + '-actions', '--refined-topic', refined,
            '--kafka', KAFKA, '--redis-url', REDIS, '--continuous', '--redis-direct', '--redis-direct-offsets', 'kafka',
            '--redis-session-timeout-ms', '6000', '--redis-heartbeat-interval-ms', '1000', '--benchmark-progress',
            '--prediction-topic', predicted, '--prediction-input-calculator', 'libs.features.redis_purchase_inputs:calculate',
            '--prediction-input-version', 'local-card167', '--session-safety-ttl-seconds', '300']

    def start(phase, fail, target, log):
        print(f'{run} {failure} {phase}', flush=True)
        return subprocess.Popen([sys.executable, '-u', __file__, '--worker', fail, str(target), *args],
                                stdout=log, stderr=subprocess.STDOUT)

    with (output / f'{failure}-stopped.log').open('w') as log:
        stopped = start('first worker', failure, target, log)
        try:
            assert stopped.wait(timeout=75) != 0
        finally:
            if stopped.poll() is None:
                stopped.kill()
                stopped.wait()
    assert 'INJECTED_' + failure in (output / f'{failure}-stopped.log').read_text(encoding='utf-8')
    before = snapshot(client, rows)
    before['committed_offsets'] = positions(refined, run)
    raw_before = requests(predicted)
    if failure in LUA_FAILURES:
        position = before['current'][first].get('processed_position')
        if failure == 'partial-user':
            assert position is None and not before['purchase_items'] and before['day_positions'][f'pos:{run}:0'] == '0'
        else:
            assert position == f'{run}:0:0' and '101' in before['purchase_items'] and before['views']['102'] >= 1
            revision = before['sessions'][purchase['session_id']]['feature_revision']
            assert revision == f"{run}:0:{int(failure == 'partial-session')}"
        assert before['committed_offsets']['0'] <= 0  # Purchase and view were in the same uncommitted poll.
    else:
        assert [row['input_event_id'] for row in raw_before] == [eligible['event_id']]
        assert bool(before['current'][second]) == (failure == 'after-redis')
        assert before['committed_offsets']['1'] < 1

    with (output / f'{failure}-restarted.log').open('w') as log:
        restarted = start('restart same group', 'none', '', log)
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if positions(refined, run) == {'0': 2, '1': 1}:
                    break
                if restarted.poll() is not None:
                    raise RuntimeError('Redis worker exited during recovery')
                time.sleep(.3)
            else:
                raise TimeoutError('Kafka consumer offsets did not reach the end')
        finally:
            restarted.terminate()
            restarted.wait(timeout=15)
    observed = snapshot(client, rows)
    assert observed['views'] == {'102': 2} and observed['day_revision'] == 3
    assert set(observed['interest_by_session']['102']) == {purchase['session_id'], eligible['session_id']}
    assert all(item['views'] == 1 for item in observed['interest_by_session']['102'].values())
    assert observed['current'][first]['processed_position'] == f'{run}:0:1'
    assert observed['current'][second]['processed_position'] == f'{run}:1:0'
    assert observed['purchase_positions'] == {'0': f'{run}:0:0'} and set(observed['purchase_items']) == {'101'}
    assert observed['day_positions'] == {f'pos:{run}:0': '1', f'pos:{run}:1': '0'}
    for session in {row['session_id'] for row in rows}:
        expected_ids = [row['event_id'] for row in rows if row['session_id'] == session]
        assert [row['event_id'] for row in observed['session_events'][session]] == expected_ids
    assert set(observed['browser_purchases'][first]) == {'101'}
    assert observed['browser_purchases'][second] == {}

    sent = requests(predicted)
    assert {msg['input_event_id'] for msg in sent} == {eligible['event_id']}
    assert len(sent) == (2 if failure == 'after-publish' else 1) and all(len(msg['inputs']) == 6 for msg in sent)
    assert all({k: v for k, v in msg.items() if k not in ('produced_at_utc', 'produced_at')} ==
               {k: v for k, v in sent[0].items() if k not in ('produced_at_utc', 'produced_at')} for msg in sent)
    # A local receiver fixture tests replayable identity; the team serving process is separate.
    with closing(sqlite3.connect(':memory:')) as sink:
        sink.execute('CREATE TABLE results (source TEXT, run TEXT, event TEXT, PRIMARY KEY(source, run, event))')
        sink.executemany('INSERT OR IGNORE INTO results VALUES(?, ?, ?)',
                         [(msg['source'], msg['replay_run_id'], msg['input_event_id']) for msg in sent])
        unique, = sink.execute('SELECT count(*) FROM results').fetchone()
    assert unique == 1
    client.delete(DAY_KEY, PURCHASE_KEY)
    return {'run_id': run, 'before_restart': before, 'after_restart': observed,
            'raw_requests_before_restart': len(raw_before), 'raw_requests': len(sent),
            'unique_local_prediction_results': unique, 'prediction_missing': 0, 'local_result_duplicates': 0,
            'full_session_events_missing': 0, 'full_session_events_duplicates': 0,
            'browser_purchase_missing': 0,
            'post_purchase_requests': 0, 'final_committed_offsets': {'0': 2, '1': 1}}


def main():
    if sys.argv[1] == '--worker':
        worker(*sys.argv[2:4], sys.argv[4:])
        return
    output = Path(sys.argv[1])
    with redis.Redis.from_url(REDIS, decode_responses=True, socket_timeout=5) as client:
        if client.dbsize() != 0:
            raise RuntimeError('Use a dedicated empty Redis logical database')
        report = {'scope': 'real Kafka, Redis and ML input function; local deduplicating prediction receiver fixture',
                  'cases': {}}
        for failure in (*LUA_FAILURES, 'after-publish', 'after-redis'):
            report['cases'][failure] = verify_case(output, client, failure)
            (output / 'verification.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
