"""Verify replay-clock expiration and Kafka partial publication against both Redis sinks."""
import json
from user_state_storage import load_user_state
import os
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import redis
from confluent_kafka.admin import NewTopic

from tool_kafka import acknowledged_producer, create_topics, open_consumer, send_record, snapshot_records, topic_bounds
from verify_recent_actions import BOOTSTRAP, COMPOSE, DOCKER, OUTPUT, wait_for, worker


def records(topic, committed):
    with closing(open_consumer(BOOTSTRAP, committed=committed)) as consumer:
        return [json.loads(message.value()) for message in
                snapshot_records(consumer, topic, topic_bounds(consumer, topic), timeout=20)]


def verify():
    run = 'data07-' + uuid4().hex[:8]
    output = OUTPUT / run
    output.mkdir(parents=True)
    action, refined = (f'{run}-{name}' for name in ('action', 'refined'))
    ttl_run = f'{run}-ttl'
    ttl_action, ttl_refined = (f'{ttl_run}-{name}' for name in ('action', 'refined'))
    create_topics(BOOTSTRAP, [NewTopic(name, 2, 1, config={'message.timestamp.type': 'LogAppendTime'})
                              for name in (action, refined, ttl_action, ttl_refined)])
    base = datetime(2019, 11, 17, tzinfo=timezone.utc)

    def event(seq, user, seconds, product=51):
        return {'event_id': f'{run}.csv.gz:{seq}', 'source': f'{run}.csv.gz', 'event_seq': seq,
                'event_time': (base + timedelta(seconds=seconds)).isoformat(),
                'product_id': product, 'event_type': 'view', 'user_id': user}

    def send(topic, items):
        with acknowledged_producer(BOOTSTRAP) as producer:
            for partition, payload in items:
                key = str(payload['user_id'])
                send_record(producer, topic, key=key.encode(), value=json.dumps(payload).encode(),
                            partition=partition, timeout=15)

    def totals(log):
        lines = log.read_text(encoding='utf-8', errors='replace').splitlines()
        rows = [json.loads(line.partition(' ')[2]) for line in lines if line.startswith('DATA06_REDIS ')]
        return sum(row['applied'] for row in rows), sum(row['skipped'] for row in rows)

    def spark(name, stage, run_id, src, dst, *options, failure=None):
        path = output / f'{name}.log'
        with path.open('wb') as log:
            result = subprocess.run(DOCKER + ['-e', 'PYTHONPATH=/code:/opt/data06-python',
                                    '--entrypoint', '/opt/spark/bin/spark-submit', 'spark',
                                    '--master', 'local[2]', '--driver-memory', '1g',
                                    '--conf', 'spark.jars.ivySettings=/code/ivy.xml',
                                    '--conf', 'spark.jars.ivy=/state/ivy',
                                    '--packages', 'io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0',
                                    '/code/stream.py', '--stage', stage, '--run-id', run_id,
                                    '--topic', src, '--refined-topic', dst, *options],
                                    stdout=log, stderr=subprocess.STDOUT, timeout=250)
        if failure is not None:
            assert result.returncode != 0 and failure in path.read_text(encoding='utf-8', errors='replace'), path
        elif result.returncode:
            raise RuntimeError(path.read_text(encoding='utf-8', errors='replace')[-9000:])

    original = [(0, event(0, 71, 0)), (0, event(1, 71, 1, 52)),
                (1, event(2, 72, 0)), (1, event(3, 72, 1, 53))]
    send(action, original)
    spark('01-partial-aborted', 'decision', run, action, refined, '--fail', 'decision-partial-publish',
          failure='INJECTED_DECISION_PARTIAL_PUBLISH')
    assert not records(refined, committed=True)
    assert [(r['origin_partition'], r['origin_offset']) for r in records(refined, committed=False)] == [(1, 1)]

    # Start the direct reader and prove the partially published record was not applied before replay.
    redis_options = ['--stage', 'redis', '--run-id', run, '--topic', action, '--refined-topic', refined,
                     '--redis-direct', '--redis-direct-offsets', 'kafka', '--continuous', '--benchmark-progress']
    with redis.Redis(host='127.0.0.1', port=36606, decode_responses=True, socket_timeout=5) as direct:
        with worker(output, f'{run}-direct', redis_options) as (process, log):
            wait_for(lambda: 'DATA06_REDIS_READY' in log.read_text(encoding='utf-8', errors='replace'), process, log)
            assert not any(direct.scan_iter(match=f'data06:{run}:user:*'))
            spark('02-decision-replay', 'decision', run, action, refined)
            confirmed = records(refined, committed=True)
            assert len(confirmed) == 4 and all(r['status'] == 'accepted' for r in confirmed)
            duplicate = next(r for r in confirmed if r['origin_partition'] == 1 and r['origin_offset'] == 1)
            send(refined, [(1, duplicate)])

            wait_for(lambda: totals(log) == (4, 1), process, log)
            direct_state = {key: load_user_state(direct.get(key)) for key in direct.scan_iter(match=f'data06:{run}:user:*')}

    spark('03-spark-redis', 'redis', run, action, refined, '--redis-url', 'redis://redis:6379/12')
    assert totals(output / '03-spark-redis.log') == (4, 1)
    with redis.Redis(host='127.0.0.1', port=36606, db=12, decode_responses=True, socket_timeout=5) as store:
        spark_state = {key: load_user_state(store.get(key)) for key in store.scan_iter(match=f'data06:{run}:user:*')}
    for states in (direct_state, spark_state):
        assert len(states) == 2
        for user, ids in {71: [original[0][1]['event_id'], original[1][1]['event_id']],
                          72: [original[2][1]['event_id'], original[3][1]['event_id']]}.items():
            assert [row['event_id'] for row in states[f'data06:{run}:user:{user}']['history']] == ids
    visible = records(refined, committed=True)
    physical = records(refined, committed=False)
    p1 = lambda rows: [row['origin_offset'] for row in rows if row['origin_partition'] == 1]
    assert p1(physical) == [1, 0, 1, 1] and p1(visible) == [0, 1, 1]

    held = event(10, 73, 0)
    send(ttl_action, [(0, held), (0, event(11, 73, 10_799)), (0, held)])
    spark('04-ttl-before', 'decision', ttl_run, ttl_action, ttl_refined, '--decision-id-retention-seconds', '10800')
    send(ttl_action, [(0, event(12, 73, 10_800)), (0, held)])
    spark('05-ttl-at-restart', 'decision', ttl_run, ttl_action, ttl_refined, '--decision-id-retention-seconds', '10800')
    statuses = [row['status'] for row in records(ttl_refined, committed=True)]
    assert statuses == ['accepted', 'accepted', 'duplicate', 'accepted', 'late'], statuses
    report = {'run_id': run, 'complete': True, 'partitions': 2, 'physical_partition_1': p1(physical),
              'committed_partition_1': p1(visible), 'redis_direct': {'applied': 4, 'duplicate_skipped': 1},
              'redis_spark': {'applied': 4, 'duplicate_skipped': 1}, 'missing': 0, 'duplicate_apply': 0,
              'retention_seconds': 10800, 'retention_statuses_across_restart': statuses}
    (output / 'verification.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(output, flush=True)
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    os.environ.update(DATA06_KAFKA_PORT='39440', DATA06_REDIS_PORT='36606')
    subprocess.run(COMPOSE + ['up', '-d', '--wait', 'kafka', 'redis'], check=True, timeout=120)
    verify()
