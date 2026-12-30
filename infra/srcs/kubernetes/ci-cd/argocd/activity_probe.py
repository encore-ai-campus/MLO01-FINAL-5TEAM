"""Read-only activity checks run inside the existing application containers."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def request(port, path, payload=None):
    conn = HTTPConnection('127.0.0.1', port, timeout=8)
    try:
        conn.request('GET' if payload is None else 'POST', path,
                     None if payload is None else json.dumps(payload), {'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('activity unavailable')
        return response.read().decode()
    finally:
        conn.close()


def conversion(text):
    def gauge(name):
        prefix = 'rec_conversion_request_' + name
        rows = re.findall('^' + prefix + r'(?:\{partition="([0-9]+)"\})? ([0-9]+)$', text, re.M)
        values = {key: int(value) for key, value in rows}
        if not rows or len(rows) != len(values):
            raise ValueError('missing or duplicate gauge')
        return values

    available = gauge('lag_available')
    lag, buffered = gauge('lag'), gauge('buffered')
    running = gauge('in_flight')
    if ('' in available or running.keys() != {''} or
            not (available.keys() == lag.keys() == buffered.keys())):
        raise ValueError('incomplete partition metrics')
    return dict(metrics_valid=all(v == 1 for v in available.values()),
                requests_idle=running[''] == 0,
                published_and_committed=not any(lag.values()) and not any(buffered.values()))


def clock(client):
    # Read the producer's clock directly. The web screen can be pinned to live traffic.
    before = client.hgetall('rec:clock:current')
    state = before['status']
    if state not in ('no_replay', 'replaying', 'operator_paused', 'waiting_daily_batch'):
        raise ValueError('unrecognized replay state')
    run = before.get('replay_run_id') or before.get('last_run_id')
    if not run or (state == 'no_replay') != (not before.get('replay_run_id')):
        raise ValueError('ambiguous replay run')
    history = client.hvals('rec:replay:daily_progress:' + run)
    after = client.hgetall('rec:clock:current')
    if (after.get('last_run_id') != run or after['status'] != state
            or after.get('replay_run_id') != before.get('replay_run_id')):
        raise ValueError('run changed during read')
    records = [json.loads(value) for value in history]
    return dict(replay_idle=state == 'no_replay',
                quality_ok=all(isinstance(item, dict) and 'blocked' not in item for item in records))


def tracking_idle():
    page = json.loads(request(5000, '/api/2.0/mlflow/experiments/search', {'max_results': 1000}))
    if not isinstance(page, dict) or not isinstance(page.get('experiments'), list):
        raise ValueError('invalid experiment response')
    ids = [row.get('experiment_id') for row in page['experiments'] if isinstance(row, dict)]
    if (not ids or len(ids) != len(page['experiments']) or page.get('next_page_token', '') != ''
            or not all(isinstance(i, str) and i.strip() for i in ids) or len(set(ids)) != len(ids)):
        raise ValueError('incomplete experiment list')
    for state in ('RUNNING', 'SCHEDULED'):
        result = json.loads(request(5000, '/api/2.0/mlflow/runs/search', {
            'experiment_ids': ids, 'filter': "attributes.status = '" + state + "'", 'max_results': 1}))
        if (not isinstance(result, dict) or set(result) - {'runs', 'next_page_token'}
                or not isinstance(result.get('runs', []), list)
                or not isinstance(result.get('next_page_token', ''), str)):
            raise ValueError('invalid tracking status')
        if result.get('runs') or result.get('next_page_token'):
            return False
    return True


def dags_idle():
    from sqlalchemy import create_engine

    engine = create_engine(os.environ['AIRFLOW__DATABASE__SQL_ALCHEMY_CONN'], hide_parameters=True)
    if engine.dialect.name != 'postgresql':
        raise ValueError('unsupported metadata database')
    with engine.connect() as connection:
        connection.exec_driver_sql('SET TRANSACTION READ ONLY')
        connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
        return connection.exec_driver_sql("""
            SELECT NOT EXISTS (SELECT 1 FROM dag_run
                WHERE state IS NULL OR state NOT IN ('success', 'failed'))
            AND NOT EXISTS (SELECT 1 FROM task_instance
                WHERE state NOT IN ('success', 'failed', 'removed', 'skipped', 'upstream_failed'))
        """).scalar_one()


def caught_up(client, topics, partitions):
    from confluent_kafka import TopicPartition

    if not isinstance(partitions, dict) or len(set(topics)) != len(topics) or set(topics) != set(partitions):
        raise ValueError('unexpected source topics')
    idle = True
    for topic in topics:
        meta = client.list_topics(topic, timeout=8).topics[topic]
        offsets = partitions[topic]
        if (meta.error or not meta.partitions or not isinstance(offsets, dict)
                or set(offsets) != set(map(str, meta.partitions))):
            raise ValueError('missing Kafka partition')
        for number in meta.partitions:
            low, high = client.get_watermark_offsets(TopicPartition(topic, number), timeout=5)
            value = offsets[str(number)]
            if type(value) is not int or not 0 <= low <= value <= high:
                raise ValueError('offset outside retention')
            idle &= value == high
    return idle


def spark_offsets(uri, batch):
    feedback = uri.endswith('/feedback/feedback-bronze-1216/checkpoint')

    def read(*args):
        return subprocess.run(['java', '-Xmx256m' if feedback else '-Xmx96m', '-cp', '/opt/hadoop/conf:/opt/spark/jars/*',
                               'org.apache.hadoop.fs.FsShell', *args],
                              capture_output=True, text=True, timeout=85 if feedback else 20, check=True).stdout

    if not re.fullmatch(r's3a://[a-zA-Z0-9._/-]+', uri) or '..' in uri.split('/'):
        raise ValueError('invalid checkpoint')
    if type(batch) is not int or batch < 0:
        raise ValueError('invalid checkpoint batch')
    folder = uri + '/offsets'
    version, metadata, source = read('-cat', f'{folder}/{batch}').splitlines()
    if version != 'v1' or not isinstance(json.loads(metadata), dict):
        raise ValueError('unsupported offset log')
    latest = max(int(n) for n in re.findall(r'/offsets/([0-9]+)\s*$', read('-ls', folder), re.M))
    if latest < batch:
        raise ValueError('offset log behind committed batch')
    return latest == batch, json.loads(source)


def stream(app, state):
    from confluent_kafka import Consumer

    redis = app == 'redis-consumer'
    if redis:
        complete, partitions = True, {os.environ['REFINED_TOPIC']: state['positions']}
    else:
        complete, partitions = spark_offsets(state['identity'][0], state['positions']['committed'])
    if app == 'feedback-bronze-1216':
        topics = ['rec_feedback']
        brokers = state['brokers']
    else:
        brokers = os.environ['KAFKA_BOOTSTRAP_SERVERS']
        topics = [os.environ['REFINED_TOPIC'] if redis else os.environ['ACTION_TOPIC']]
        if app == 'delta':
            topics.append(os.environ['REFINED_TOPIC'])
    # Metadata and watermarks only. Never join a running consumer group or move offsets.
    client = Consumer({'group.id': 'team5-cd-observer', 'bootstrap.servers': brokers,
                       'enable.auto.commit': False, 'enable.auto.offset.store': False,
                       'allow.auto.create.topics': False})
    try:
        return dict(batches_committed=complete, caught_up=caught_up(client, topics, partitions))
    finally:
        client.close()


def main(name):
    if name in ('clock', 'cart-worker'):
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'cartsite.settings')
        import django
        django.setup()
        from store.projection import redis_client
        client = redis_client()
        if name == 'clock':
            return clock(client)
        # The drain acknowledgement covers current transactions; the DB outbox may still grow.
        return dict(redis_ok=client.ping(), drain_supported=Path('/tmp/team5-worker-drain/ready').is_file())
    if name == 'conversion-request-worker':
        return dict(conversion(request(9108, '/metrics')),
                    drain_supported=Path('/tmp/team5-worker-drain/ready').is_file())
    if name == 'mlflow':
        return dict(tracking_idle=tracking_idle())
    if name == 'airflow':
        return dict(dags_idle=dags_idle())
    return stream(name, json.loads(sys.argv[2]))


if __name__ == '__main__':
    try:
        print(json.dumps(main(sys.argv[1])))
    except Exception as exc:
        sys.exit('Activity check failed: ' + type(exc).__name__)
