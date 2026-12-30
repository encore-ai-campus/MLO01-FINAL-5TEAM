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
    feedback = '/feedback/feedback-bronze-1216/checkpoint/' in args[-1]
    result = subprocess.run(['java', '-Xmx256m' if feedback else '-Xmx96m', '-cp', '/opt/hadoop/conf:/opt/spark/jars/*',
                             'org.apache.hadoop.fs.FsShell', *args],
                            capture_output=True, check=True, text=True, timeout=85 if feedback else 20)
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


def assignments(group, topic):
    """Read the broker's actual assignments without joining the consumer group."""
    from confluent_kafka.admin import AdminClient

    admin = AdminClient({'bootstrap.servers': os.environ['KAFKA_BOOTSTRAP_SERVERS']})
    future = admin.describe_consumer_groups([group], request_timeout=8)[group]
    info = future.result(timeout=10)
    if info.group_id != group or info.state.name != 'STABLE':
        raise ValueError('Redis consumer group not stable')
    owners = {}
    for member in info.members:
        host = member.host.lstrip('/')
        if not host or host in owners:
            raise ValueError('duplicate group host')
        parts = member.assignment.topic_partitions
        if not parts or any(p.topic != topic for p in parts):
            raise ValueError('wrong or empty subscription')
        owners[host] = [str(p.partition) for p in parts]
    return owners


def redis_files(name):
    """Read only the known files in one running container. Do not import the target code."""
    if name == 'redis-consumer':
        files = ('/opt/data06/stream.py', '/opt/data06/redis_kafka.py', '/opt/data06/replay_policy.py')
    elif name == 'redis-recovery-watcher':
        files = ('/opt/redis-recovery/verify-saved-restart.py', '/opt/redis-recovery/partitioned_restart.py',
                 '/opt/data06/redis_recovery_ready.py')
    else:
        raise ValueError('unexpected Redis role')
    return {Path(f).name: hashlib.sha256(Path(f).read_bytes().replace(b'\r\n', b'\n')).hexdigest()
            for f in files}


def main(app, mode=None):
    if mode == 'files':
        print(json.dumps(redis_files(app)))
        return
    print(json.dumps(stream_state(app, mode)))


def stream_state(app, mode):
    run = app if app == 'feedback-bronze-1216' else os.environ['RUN_ID']
    if not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', run):
        raise ValueError('invalid run')
    if app == 'redis-consumer':
        if 'DATA06_REDIS_GROUP_ID' in os.environ:
            raise ValueError('unexpected group override')
        result = {} if mode == 'member' else kafka(run)
        if mode == 'group':
            result['owners'] = assignments(*result['identity'])
        if mode:
            for key, name in (('code', 'redis_kafka.py'), ('policy_code', 'replay_policy.py')):
                raw = (Path('/opt/data06') / name).read_bytes()
                result[key] = hashlib.sha256(raw.replace(b'\r\n', b'\n')).hexdigest()
    else:
        result = checkpoint(app, run, os.environ['DATA06_CHECKPOINT_ROOT'])
    if app == 'delta' and mode == 'mounted':
        result['code'] = {name: hashlib.sha256((Path('/opt/data06') / name).read_bytes()
                          .replace(b'\r\n', b'\n')).hexdigest()
                          for name in ('refined.py', 'delta_memory.py', 'feature_history.py')}
    result['run'] = run
    result['env'] = {key: fingerprint(value) for key, value in os.environ.items()
                     if key in ('HADOOP_CONF_DIR', 'KAFKA_BOOTSTRAP_SERVERS', 'RUN_ID', 'ACTION_TOPIC',
                                'REFINED_TOPIC', 'DATA06_BRONZE_DELTA_URI', 'DATA06_SILVER_DELTA_URI',
                                'DATA06_GOLD_DELTA_URI', 'DATA06_CHECKPOINT_ROOT', 'DATA06_REPLAY_SPEED',
                                'DATA06_DECISION_ID_RETENTION_SECONDS', 'DATA06_STARTING_OFFSETS_JSON',
                                'DATA06_FEEDBACK_DELTA_URI', 'DATA06_FEEDBACK_TABLE_NAME', 'PYSPARK_SUBMIT_ARGS',
                                'DATA06_INTEREST_STORAGE_FORMAT', 'DATA06_USER_STATE_STORAGE_FORMAT',
                                'DATA06_DELTA_BOUNDED_HISTORY_COLLECT', 'DATA06_DELTA_BROADCAST_SESSION_KEYS',
                                'DATA06_DELTA_CACHE_RELEASE_BATCHES', 'DATA06_DELTA_EVENT_ID_PRUNING',
                                'DATA06_DELTA_HISTORY_MAX_ROWS', 'DATA06_DELTA_RECENT_HISTORY_FILTER',
                                'DATA06_DELTA_SCHEDULER_METRICS', 'DATA06_DELTA_STATIC_HISTORY_FILTER')}
    return result


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        sys.exit('Stream checkpoint unavailable: ' + type(exc).__name__)
