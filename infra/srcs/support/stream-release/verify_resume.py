"""Verify fresh Kafka events across a disposable streaming worker replacement."""
import argparse
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import uuid

from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
import redis

from redis_contract import load_user_state, user_key

STATE = Path('/state')
STREAM = Path('/repo/data-pipeline/data06/stream.py')
KAFKA = 'kafka:9092'
REDIS = 'redis://redis:6379/0'
KAFKA_CONFIG = {'bootstrap.servers': KAFKA, 'allow.auto.create.topics': False}
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
USER = '2053013555631882655'
SPARK = ('/opt/spark/bin/spark-submit', '--master', 'local[2]', '--driver-memory', '1400m',
         '--conf', 'spark.ui.enabled=false', '--conf', 'spark.driver.host=127.0.0.1')
TIMEOUT = 240


def need(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def topics(run):
    return {name: f'{run}-{name}' for name in ('actions', 'refined', 'feedback')}


def paths(run):
    return {
        'decision': STATE / 'split' / run / 'decision-spark-checkpoint',
        'delta': STATE / 'split' / run / 'delta-checkpoint',
        'feedback': STATE / 'feedback' / run / 'checkpoint',
    }


def publish(run, index):
    stamp = (START + timedelta(seconds=index)).isoformat()
    event_id, log_id = f'cd-smoke.csv:{index}', f'{run}-impression-{index}'
    product = str(1000 + index)
    action = dict(schema_version='1', source='replay', replay_run_id=run, event_id=event_id,
                  source_file='cd-smoke.csv', source_row=index, sequence=index, user_id=USER,
                  event_time_utc=stamp, replay_time_utc=stamp, produced_at_utc=stamp,
                  event_type='view', product_id=product, category_id='9', price=22.0)
    feedback = dict(schema_version='1', log_id=log_id, log_type='impression', source='web',
                    replay_run_id=run, event_time_utc=stamp, replay_time_utc=stamp, produced_at_utc=stamp,
                    raw_session_id='local-browser', user_id=USER, request_id=f'{run}-{index}',
                    product_id=product, position=1, rec_model_version='local-smoke', is_fallback=False)
    producer = Producer(dict(KAFKA_CONFIG, acks='all', **{'enable.idempotence': True}))
    deliveries = []
    for channel, key, value in (('actions', USER, action), ('feedback', log_id, feedback)):
        producer.produce(topics(run)[channel], partition=0, key=key, value=json.dumps(value),
                         on_delivery=lambda err, msg: deliveries.append((err, msg.partition(), msg.offset())))
    need(producer.flush(15) == 0 and deliveries == [(None, 0, index)] * 2,
         'Kafka did not acknowledge both fixture events at the expected positions')
    print('STREAM_SMOKE_PUBLISHED', json.dumps(dict(event_id=event_id, log_id=log_id, offset=index)), flush=True)


def commands(run):
    names = topics(run)
    args = ('--run-id', run, '--topic', names['actions'], '--refined-topic', names['refined'],
            '--kafka', KAFKA, '--continuous', '--trigger', '3 seconds')
    return {
        'decision': (*SPARK, str(STREAM), '--stage', 'decision', *args,
                     '--decision-state-store', 'spark', '--decision-state-partitions', '2',
                     '--decision-publisher', 'atomic', '--replay-speed', '10'),
        'delta': (*SPARK, str(STREAM), '--stage', 'delta', *args),
        'feedback': (*SPARK, str(STREAM), '--feedback-stage', 'ingest', '--run-id', run,
                     '--kafka', KAFKA, '--topic', names['feedback'], '--continuous', '--trigger', '3 seconds'),
        'redis': (sys.executable, str(STREAM), '--stage', 'redis', *args, '--redis-direct',
                  '--redis-direct-offsets', 'kafka', '--redis-url', REDIS, '--batch-size', '32'),
    }


def read_checkpoint(path):
    """Read the offsets of a committed epoch rather than an in-progress offset file."""
    commits = [int(p.name) for p in (path / 'commits').glob('*') if p.name.isdecimal()]
    if not commits:
        return None
    batch = max(commits)
    version, _, source = (path / 'offsets' / str(batch)).read_text(encoding='utf-8').splitlines()
    need(version == 'v1', 'Unexpected Spark checkpoint format')
    return dict(id=json.loads((path / 'metadata').read_bytes())['id'], batch=batch, offsets=json.loads(source))


def redis_position(consumer, run):
    part, = consumer.committed([TopicPartition(topics(run)['refined'], 0)], timeout=5)
    need(not part.error, 'Cannot verify Redis consumer group checkpoint')
    return part.offset


@contextmanager
def running(logdir, name, args):
    path = logdir / (name + '.log')
    with path.open('wb') as log:
        proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield proc, path
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def wait_for(workers, test, reason):
    deadline = monotonic() + TIMEOUT
    while monotonic() < deadline:
        for name, (proc, _) in workers.items():
            need(proc.poll() is None, f'{name} exited before validation')
        value = test()
        if value:
            return value
        sleep(1)
    raise RuntimeError(reason)


def ready(workers):
    markers = {'decision': b'DATA06_DRIVER_METADATA_LIMITS', 'delta': b'DATA06_DELTA_CONFIG',
               'feedback': b'DATA06_DRIVER_METADATA_LIMITS', 'redis': b'DATA06_REDIS_READY'}
    return all(markers[name] in path.read_bytes() for name, (_, path) in workers.items())


def completed(run, consumer, next_offset, refined_next, refined_end):
    names = topics(run)
    expected = {'decision': ('actions',), 'delta': ('actions', 'refined'), 'feedback': ('feedback',)}
    observed = {name: read_checkpoint(path) for name, path in paths(run).items()}
    for writer, channels in expected.items():
        if not observed[writer] or observed[writer]['offsets'] != {
                names[channel]: {'0': refined_end if channel == 'refined' else next_offset} for channel in channels}:
            return None
    if redis_position(consumer, run) != refined_next:
        return None
    return observed


def refined_event(reader, run, index):
    message = reader.poll(0.2)
    if message is None:
        return None
    need(not message.error(), 'Cannot read committed refined output')
    event = json.loads(message.value())
    need(message.partition() == 0 and event['origin_offset'] == index and event['status'] == 'accepted'
         and event['run_id'] == run and event['event_id'] == f'cd-smoke.csv:{index}',
         'Refined Kafka event did not match the new accepted fixture')
    return message.offset() + 1


def initialize_redis(run):
    from delta.tables import DeltaTable
    from feature_history import HISTORY_SCHEMA
    from redis_recovery_ready import verify_and_publish
    from stream import spark_session

    spark = spark_session('cd-stream-empty-redis-bootstrap')
    try:
        snapshot = STATE / 'split' / run / 'gold_session_feature'
        spark.createDataFrame([], HISTORY_SCHEMA).write.format('delta').save(str(snapshot))
        version = DeltaTable.forPath(spark, str(snapshot)).history(1).first().version
        rows = spark.read.format('delta').option('versionAsOf', version).load(str(snapshot)).count()
        need(rows == 0, 'The initial Delta snapshot must be empty')
        with redis.Redis.from_url(REDIS, decode_responses=True, socket_timeout=4) as client:
            manifest = dict(db=0, writers_paused=True, run_id=run, replay_run_id=run,
                            redis_server_run_id=client.info('server')['run_id'],
                            checkpoint=str(paths(run)['delta']), delta_versions={'gold_session_feature': version},
                            behavior_boundary={'0': 0}, empty_snapshot_verified=True,
                            feature_history_rows=rows, expected={})
            need(verify_and_publish(client, manifest)['ready'], 'Redis empty snapshot verification failed')
    finally:
        spark.stop()


def inspect_delta(run, index):
    from delta.tables import DeltaTable
    from stream import spark_session

    spark = spark_session('cd-stream-readback')
    try:
        ids = [f'cd-smoke.csv:{i}' for i in range(index + 1)]
        logs = [f'{run}-impression-{i}' for i in range(index + 1)]
        tables = {
            'bronze_behavior': (STATE / 'split' / run / 'bronze_behavior', 'event_id', 'behavior_offset', ids),
            'silver_behavior': (STATE / 'split' / run / 'silver_behavior', 'event_id', 'behavior_offset', ids),
            'bronze_feedback': (STATE / 'feedback' / run / 'bronze_feedback', 'log_id', 'feedback_offset', logs),
        }
        results = {}
        for name, (path, identity, offset, expected) in tables.items():
            frame = spark.read.format('delta').load(str(path))
            rows = frame.select(identity, offset, 'replay_run_id').orderBy(offset).collect()
            observed = [tuple(row) for row in rows]
            need(observed == [(value, i, run) for i, value in enumerate(expected)],
                 f'{name} is missing fresh data, changed old data, or contains duplicates')
            if name == 'silver_behavior':
                need(frame.where("judge_result IS NULL OR judge_result <> 'passed'").isEmpty(),
                     'The fixture behavior did not pass actual Spark decisions')
            version = DeltaTable.forPath(spark, str(path)).history(1).first().version
            results[name] = dict(version=version, rows=observed)
        print('STREAM_SMOKE_DELTA ' + json.dumps(results), flush=True)
    finally:
        spark.stop()


def delta_evidence(run, index):
    result = subprocess.run([*SPARK, __file__, 'readback', '--run', run, '--index', str(index)],
                            capture_output=True, text=True, timeout=TIMEOUT)
    if result.returncode:
        print(result.stdout[-5000:], flush=True)
        print(result.stderr[-18000:], flush=True)
        raise RuntimeError('Delta row verification failed')
    prefix = 'STREAM_SMOKE_DELTA '
    row, = [line for line in result.stdout.splitlines() if line.startswith(prefix)]
    return json.loads(row[len(prefix):])


def verify_redis(run, index):
    key = user_key(run, USER)
    with redis.Redis.from_url(REDIS, decode_responses=True, socket_timeout=4) as client:
        raw = client.get(key)
        need(raw is not None, 'Redis user state was not persisted')
        row = load_user_state(raw)
        ids = [f'cd-smoke.csv:{i}' for i in range(index + 1)]
        need([event['event_id'] for event in row['history']] == ids and
             int(row['origin_offset']) == index and row['features']['event_count'] == len(ids)
             and row['features']['last_event_id'] == ids[-1]
             and set(map(str, row['features']['viewed_product_ids'])) == {str(1000 + i) for i in range(index + 1)},
             'Redis stored event IDs, offset or viewed products do not match')
        return dict(key=key, ids=ids, origin_offset=index, views=len(ids))


def phase(replacement):
    receipt = STATE / 'smoke-baseline.json'
    if replacement:
        before = json.loads(receipt.read_bytes())
        run = before['run']
        index = 1
    else:
        need(not receipt.exists(), 'Use an unused Compose project for baseline')
        before = None
        run = 'cd-stream-' + uuid.uuid4().hex[:12]
        index = 0
        admin = AdminClient(KAFKA_CONFIG)
        future = admin.create_topics([NewTopic(name, 1, 1, config={'message.timestamp.type': 'LogAppendTime'})
                                      for name in topics(run).values()])
        for task in future.values():
            task.result(timeout=20)
        subprocess.run([*SPARK, __file__, 'bootstrap', '--run', run], check=True, timeout=TIMEOUT)
    os.environ['DATA06_FEEDBACK_TABLE_NAME'] = 'bronze_feedback'
    spark_python = Path('/opt/spark/python/lib')
    pyspark = [str(p) for p in spark_python.glob('*.zip')]
    os.environ['PYTHONPATH'] = os.pathsep.join([os.environ['PYTHONPATH'], *pyspark])
    settings = dict(KAFKA_CONFIG, **{'enable.auto.commit': False, 'enable.auto.offset.store': False,
                                     'isolation.level': 'read_committed', 'auto.offset.reset': 'error'})
    with (closing(Consumer(dict(settings, **{'group.id': run + '-redis-group'}))) as verifier,
          closing(Consumer(dict(settings, **{'group.id': run + '-smoke-reader'}))) as reader):
        refined = TopicPartition(topics(run)['refined'], 0, before['redis_group_next_offset'] if before else 0)
        reader.assign([refined])
        with tempfile.TemporaryDirectory() as directory:
            logdir = Path(directory)
            try:
                with ExitStack() as stack:
                    workers = {name: stack.enter_context(running(logdir, name, cmd))
                               for name, cmd in commands(run).items()}
                    wait_for(workers, lambda: ready(workers), 'New workers did not start')
                    print('STREAM_SMOKE_STARTED', 'replacement' if replacement else 'baseline', flush=True)
                    if before is not None:
                        resumed = completed(run, verifier, 1, before['redis_group_next_offset'],
                                            before['refined_high_watermark'])
                        need(resumed is not None and all(
                            item['id'] == before['checkpoints'][name]['id']
                            and item['batch'] >= before['checkpoints'][name]['batch']
                            for name, item in resumed.items()),
                            'Replacement started without the original checkpoints')
                        need(verify_redis(run, 0) == before['redis'], 'Redis changed before replacement input')
                    publish(run, index)
                    refined_next = wait_for(workers, lambda: refined_event(reader, run, index),
                                            'Spark did not publish a visible refined Kafka event')
                    # read_committed consumers skip transaction markers. Spark records the broker
                    # end position, while this Redis sink commits just past the last data record.
                    _, refined_end = verifier.get_watermark_offsets(refined, timeout=5)
                    need(refined_end >= refined_next, 'Refined Kafka watermark went backwards')
                    checkpoints = wait_for(workers,
                                           lambda: completed(run, verifier, index + 1, refined_next, refined_end),
                                           'Kafka records did not reach all committed checkpoints')
            except Exception:
                for path in sorted(logdir.glob('*.log')):
                    print('---', path.name, '\n', path.read_text(errors='replace')[-9500:], flush=True)
                raise
    result = dict(run=run, checkpoints=checkpoints, delta=delta_evidence(run, index),
                  redis=verify_redis(run, index), redis_group_next_offset=refined_next,
                  refined_high_watermark=refined_end)
    if before is None:
        with receipt.open('x', encoding='utf-8') as out:
            json.dump(result, out)
    else:
        for name, checkpoint in checkpoints.items():
            original = before['checkpoints'][name]
            need(checkpoint['id'] == original['id'] and checkpoint['batch'] > original['batch'],
                 f'{name} did not continue its existing Spark checkpoint')
        for name, table in result['delta'].items():
            need(table['version'] > before['delta'][name]['version']
                 and table['rows'][:-1] == before['delta'][name]['rows'],
                 f'{name} did not preserve old rows and append a new version')
    print('STREAM_SMOKE_VERIFIED ' + json.dumps(result, sort_keys=True), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('baseline', 'replacement', 'readback', 'bootstrap'))
    parser.add_argument('--run')
    parser.add_argument('--index', type=int)
    args = parser.parse_args()
    if args.mode in ('readback', 'bootstrap') and not re.fullmatch(r'cd-stream-[a-f0-9]{12}', args.run or ''):
        parser.error('Use the generated smoke test run ID')
    if args.mode == 'readback':
        if args.index not in (0, 1):
            parser.error('Readback index must be 0 or 1')
        inspect_delta(args.run, args.index)
    elif args.mode == 'bootstrap':
        initialize_redis(args.run)
    else:
        phase(args.mode == 'replacement')
