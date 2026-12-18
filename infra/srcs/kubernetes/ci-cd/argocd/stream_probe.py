"""Read-only probe executed in an existing stream container. Never create a checkpoint."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


CHECKPOINTS = {'spark': 'decision-spark-checkpoint', 'spark-nov-full': 'decision-spark-checkpoint',
               'delta': 'delta-checkpoint', 'feedback-bronze-1216': 'checkpoint'}


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hadoop(*args):
    result = subprocess.run(['java', '-Xmx96m', '-cp', '/opt/hadoop/conf:/opt/spark/jars/*',
                             'org.apache.hadoop.fs.FsShell', *args],
                            capture_output=True, check=True, text=True, timeout=20)
    return result.stdout


def checkpoint(app, run, root):
    space = 'feedback' if app == 'feedback-bronze-1216' else 'split'
    name = CHECKPOINTS[app]
    pin = Path('/state', space, run, name + '.location.json')
    uri = '/'.join([root.rstrip('/'), space, run, name])
    if (not re.fullmatch(r's3a://[a-zA-Z0-9._/-]+', root) or '..' in root.split('/')
            or json.loads(pin.read_bytes()) != {'namespace': space, 'checkpoint': uri}):
        raise ValueError('checkpoint pin mismatch')
    # Spark writes the offset log before the commit log. An in-flight batch may be ahead.
    commits = [int(n) for n in re.findall(r'/commits/([0-9]+)\s*$', hadoop('-ls', uri + '/commits'), re.M)]
    batch = max(commits)
    if not hadoop('-cat', f'{uri}/offsets/{batch}').startswith('v1\n'):
        raise ValueError('missing Spark offset')
    ident = json.loads(hadoop('-cat', uri + '/metadata'))['id']
    if not ident:
        raise ValueError('missing Spark query ID')
    return {'identity': [uri, ident], 'positions': {'committed': batch}}


def kafka(run):
    from confluent_kafka import Consumer, TopicPartition

    group = run + '-redis-group'
    topic = os.environ['REFINED_TOPIC']
    client = Consumer({'group.id': group, 'bootstrap.servers': os.environ['KAFKA_BOOTSTRAP_SERVERS'],
                       'enable.auto.commit': False, 'enable.auto.offset.store': False,
                       'allow.auto.create.topics': False})
    try:
        meta = client.list_topics(topic, timeout=8).topics[topic]
        if meta.error or not meta.partitions:
            raise ValueError('missing topic')
        parts = [TopicPartition(topic, i) for i in meta.partitions]
        positions = {}
        for p in client.committed(parts, timeout=8):
            low, high = client.get_watermark_offsets(p, timeout=5)
            if p.error or not low <= p.offset <= high:
                raise ValueError('invalid Kafka checkpoint')
            positions[str(p.partition)] = p.offset
        if set(positions) != set(map(str, meta.partitions)):
            raise ValueError('incomplete partitions')
        return {'identity': [group, topic], 'positions': positions}
    finally:
        client.close()


def main(app):
    run = app if app == 'feedback-bronze-1216' else os.environ['RUN_ID']
    if not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', run):
        raise ValueError('invalid run')
    result = kafka(run) if app == 'redis-consumer' else checkpoint(app, run, os.environ['DATA06_CHECKPOINT_ROOT'])
    result['run'] = run
    result['env'] = {key: fingerprint(value) for key, value in os.environ.items()
                     if key in ('HADOOP_CONF_DIR', 'KAFKA_BOOTSTRAP_SERVERS', 'RUN_ID', 'ACTION_TOPIC',
                                'REFINED_TOPIC', 'DATA06_BRONZE_DELTA_URI', 'DATA06_SILVER_DELTA_URI',
                                'DATA06_GOLD_DELTA_URI', 'DATA06_CHECKPOINT_ROOT', 'DATA06_REPLAY_SPEED',
                                'DATA06_DECISION_ID_RETENTION_SECONDS', 'DATA06_STARTING_OFFSETS_JSON',
                                'DATA06_FEEDBACK_DELTA_URI', 'DATA06_FEEDBACK_TABLE_NAME', 'PYSPARK_SUBMIT_ARGS',
                                'DATA06_INTEREST_STORAGE_FORMAT', 'DATA06_USER_STATE_STORAGE_FORMAT')}
    print(json.dumps(result))


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except Exception as exc:
        sys.exit('Stream checkpoint unavailable: ' + type(exc).__name__)
