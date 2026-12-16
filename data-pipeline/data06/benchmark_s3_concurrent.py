"""Measure streaming and daily batch overlap and count S3 requests per Delta MERGE."""
import argparse
import json
import os
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from uuid import uuid4

from confluent_kafka.admin import NewTopic

from tool_kafka import acknowledged_producer, create_topics, send_record

from benchmark_refined import ROOT, Workload, event_topic_configs, read_topic, read_window
from benchmark_resources import docker, memory_bytes
from run_load_failure_check import compare_sinks
from verify_feedback import feedback_fixture
from verify_refined import markers, percentiles


PROXY = """events {}
http {
    log_format storage '$msec|$request_method|$status|$request_uri';
    access_log /dev/stdout storage;
    server {
        listen 8080;
        client_max_body_size 0;
        location / {
            proxy_set_header Host $http_host;
            proxy_request_buffering off;
            proxy_pass http://store:9090;
        }
    }
}
"""
DAILY = """
from pathlib import Path
import json
import sys
from daily_quality import stage_day, reconcile, spark_session, SparkDataFrameDataSource
from quality_gate import append_audit, evaluate, required_checks

root=Path(sys.argv[1])
root.mkdir(parents=True)
spark=spark_session(root)
try:
    stage_day(spark, '/input/nov.parquet')
    counts=reconcile(spark.table('daily_raw'), spark.table('daily_refined'))
    assert counts['passed'], counts
    source=SparkDataFrameDataSource.from_existing_session(session=spark, name='local_spark')
    contract=Path('/code/events_contract.yaml')
    result=evaluate(source, contract, required_checks(contract.read_text()))
    append_audit(spark, root/'quality_audit', 'concurrent', 1, result)
    assert result[0]=='pass', result
    print('DAILY_OK '+json.dumps({'events': counts['eligible_rows'], 'checks': result[1]}), flush=True)
finally:
    spark.stop()
"""


def configure(folder, env, daily_cpus=None, daily_snapshot_partitions=None):
    source = ROOT / 'data/data-04-user-sample-2pct/2019-Nov-sample.parquet'
    base = ['docker', 'compose', '-p', folder.name, '-f', str(ROOT / 'data06/compose.yaml')]
    config = json.loads(subprocess.check_output(base + ['--profile', 'worker', 'config', '--format', 'json'],
                                               cwd=ROOT, env=env, encoding='utf-8'))
    services = config['services']
    for name in ('redis', 'kafka'):
        services[name]['healthcheck']['interval'] = '2s'
    for name in ('state', 's3data', 'dailyivy'):
        config['volumes'][name] = {'name': f'{folder.name}_{name}'}
    proxy = folder / 'nginx.conf'
    proxy.write_text(PROXY, encoding='utf-8')
    daily = folder / 'daily.py'
    daily.write_text(DAILY, encoding='utf-8')
    services['store'] = {'image': 'adobe/s3mock:4.9.0', 'environment': {
        'COM_ADOBE_TESTING_S3MOCK_STORE_INITIAL_BUCKETS': 'delta-bench',
        'COM_ADOBE_TESTING_S3MOCK_STORE_ROOT': '/store',
        'COM_ADOBE_TESTING_S3MOCK_STORE_RETAIN_FILES_ON_EXIT': 'true',
    }, 'volumes': ['s3data:/store']}
    services['s3-proxy'] = {'image': 'nginx:1.28-alpine', 'depends_on': ['store'],
                            'volumes': [f'{proxy.as_posix()}:/etc/nginx/nginx.conf:ro']}
    spark = services['spark']
    spark['environment']['DATA06_ACTION_DELTA_URI'] = 's3a://delta-bench/actions'
    spark['environment'].update(AWS_ACCESS_KEY_ID='local-benchmark', AWS_SECRET_ACCESS_KEY='local-benchmark-only')
    spark['volumes'].append(f'{(ROOT / "data/data-05-s3-deps").as_posix()}:/s3-deps:ro')
    for name in ('stream.py', 'refined.py', 'spark_decision.py', 'redis_kafka.py', 'redis_contract.py',
                 'event_schema.py', 'recent_actions.py', 'tool_kafka.py'):
        spark['volumes'].append(f'{(ROOT / "data06" / name).as_posix()}:/opt/data06/{name}:ro')
    options = [
        '--driver-class-path', '/s3-deps/*',
        '--conf', 'spark.executor.extraClassPath=/s3-deps/*',
        '--conf', 'spark.hadoop.fs.s3a.endpoint=http://s3-proxy:8080',
        '--conf', 'spark.hadoop.fs.s3a.endpoint.region=us-east-1',
        '--conf', 'spark.hadoop.fs.s3a.path.style.access=true',
        '--conf', 'spark.hadoop.fs.s3a.connection.ssl.enabled=false',
        '--conf', 'spark.hadoop.fs.s3a.aws.credentials.provider=software.amazon.awssdk.auth.credentials.EnvironmentVariableCredentialsProvider',
        '--conf', 'spark.hadoop.fs.s3a.create.conditional.enabled=false',
    ]
    spark['entrypoint'][-1:-1] = options
    services['daily'] = {
        'image': 'mlo-data09-local:latest', 'profiles': ['worker'],
        'entrypoint': ['python', '/driver/daily.py'], 'environment': {'PYTHONPATH': '/code',
                                                                   'PYSPARK_SUBMIT_ARGS': '--driver-memory 1g pyspark-shell'},
        'volumes': ['state:/state', 'dailyivy:/ivy', f'{daily.as_posix()}:/driver/daily.py:ro',
                    f'{(ROOT / "data09").as_posix()}:/code:ro', f'{source.as_posix()}:/input/nov.parquet:ro'],
    }
    if daily_cpus is not None:
        services['daily']['cpus'] = daily_cpus
    if daily_snapshot_partitions is not None:
        services['daily']['environment']['PYSPARK_SUBMIT_ARGS'] = (
            f'--driver-memory 1g --conf spark.databricks.delta.snapshotPartitions={daily_snapshot_partitions} '
            'pyspark-shell'
        )
    path = folder / 'compose.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return base[:4] + ['-f', str(path)]


def seed_cache(destination, source, child, image):
    docker('volume', 'create', destination)
    docker('run', '--rm', '--network', 'none', '--mount', f'type=volume,source={source},target=/from,readonly',
           '--mount', f'type=volume,source={destination},target=/to', '--entrypoint', '/bin/sh',
           image, '-ec', f'test -d /from/{child} && cp -a /from/{child}/. /to/')


@contextmanager
def service(test, name, arguments, *, service_name='spark'):
    with (test.folder / f'{name}.log').open('wb') as log:
        cmd = test.compose + ['run', '--no-deps', '--rm', '--name', name, service_name, *arguments]
        proc = subprocess.Popen(cmd, cwd=ROOT, env=test.environment, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                subprocess.run(['docker', 'stop', '--time', '2', name], capture_output=True, timeout=30)
                proc.wait(timeout=20)


def collect_resources(project, names, run_id, stop):
    services = [f'{project}-{name}-1' for name in ('kafka', 'redis', 'store', 's3-proxy')]
    samples = []
    while not stop.is_set():
        running = set(docker('ps', '--filter', f'label=com.docker.compose.project={project}',
                             '--format', '{{.Names}}').splitlines())
        active = [name for name in [*names, *services] if name in running]
        if len(active) != len(names) + len(services):
            stop.wait(1)
            continue
        try:
            rows = [json.loads(line) for line in docker('stats', '--no-stream', '--format', '{{json .}}',
                                                        *active).splitlines()]
            sizes = json.loads(docker('inspect', '--size', *active))
        except subprocess.CalledProcessError:
            if names[-1] not in docker('ps', '--format', '{{.Names}}').splitlines():
                continue
            raise
        by_name = {row['Name']: memory_bytes(row['MemUsage']) for row in rows}
        if any(not by_name.get(name) for name in active):
            stop.wait(1)
            continue
        layers = sum(row['SizeRw'] or 0 for row in sizes)
        paths = [(names[0], f'/state/split/{run_id}', f'/state/feedback/{run_id}', f'/state/daily/{run_id}'),
                 (services[0], '/tmp/kraft-combined-logs'), (services[1], '/data'),
                 (services[2], '/store')]
        disk = 0
        for container, *targets in paths:
            output = docker('exec', container, '/bin/sh', '-c',
                            'for p; do if test -e "$p"; then du -sk "$p"; fi; done', 'du', *targets)
            disk += sum(int(line.split()[0]) * 1024 for line in output.splitlines())
        samples.append({'timestamp_ms': time.time_ns() // 1_000_000, 'daily_running': True,
                        'memory_bytes': sum(by_name.values()), 'spark_memory_bytes': sum(by_name.get(n, 0) for n in names),
                        'disk_bytes': disk + layers})
        stop.wait(1)
    return samples


def storage_requests(test, project, after_ms):
    stage = 'bundled' if test.bundled else 'delta'
    merged = markers((test.folder / f'{test.run_id}-live-{stage}.log').read_text(
        encoding='utf-8', errors='replace'), 'DATA06_S3_MERGE ')
    access = docker('logs', f'{project}-s3-proxy-1')
    raw = []
    for line in access.splitlines():
        parts = line.split('|', 3)
        if len(parts) == 4 and test.run_id in parts[3]:
            stamp, method, status, uri = parts
            raw.append((round(float(stamp) * 1000), method, int(status), uri))
    (test.folder / f'{test.run_id}-s3-access.json').write_text(json.dumps(raw, indent=2), encoding='utf-8')
    measured = [row for row in merged if row['started_ms'] >= after_ms]
    if {row['path'].rsplit('/', 1)[-1] for row in measured} != {'raw', 'refined'}:
        raise RuntimeError('Expected measured commits in both Delta tables')
    for row in measured:
        selected = [item for item in raw if row['started_ms'] <= item[0] <= row['finished_ms']]
        row['requests'] = dict(Counter(item[1] for item in selected))
        row['request_count'] = len(selected)
        row['write_request_count'] = sum(item[1] in ('PUT', 'POST', 'DELETE') for item in selected)
        row['elapsed_ms'] = row['finished_ms'] - row['started_ms']
    if not all(row['write_request_count'] for row in measured):
        raise RuntimeError('A measured Delta commit has no captured S3 writes')
    return measured


def latency_breakdown(test, first_ms):
    stage = 'bundled' if test.bundled else 'decision'
    log = (test.folder / f'{test.run_id}-live-{stage}.log').read_text(encoding='utf-8', errors='replace')
    timings = markers(log, 'DATA06_KEYED_TIMING ')
    batches = {batch['batch']: batch for batch in test.progress('decision', 'live')}
    points = []
    for batch in timings:
        last_classified = max(row[1] for row in batch['rows'])
        progress = batches.get(batch['batch'])
        for arrival, classified, classify_us in batch['rows']:
            if arrival >= first_ms:
                if progress is None:
                    raise RuntimeError(f"Missing Spark progress for batch {batch['batch']}")
                trigger = progress['committed_ms'] - progress['trigger_ms']
                durations = progress['durations_ms']
                points.append([arrival, classified, classify_us / 1000, last_classified,
                               batch['collected_ms'], batch['publish_started_ms'], batch['acked_ms'], trigger,
                               durations.get('addBatch', 0), durations.get('queryPlanning', 0)])
    if len(points) != test.size:
        raise RuntimeError(f'Expected {test.size} keyed timing records, got {len(points)}')
    return {
        'kafka_to_executor_decision': percentiles(points, 0, 1),
        'kafka_to_batch_start': percentiles(points, 0, 7),
        'batch_start_to_executor_decision': percentiles(points, 7, 1),
        'batch_add_batch': percentiles([(0, row[8]) for row in points], 0, 1),
        'batch_query_planning': percentiles([(0, row[9]) for row in points], 0, 1),
        'executor_classification_only': percentiles([(0, row[2]) for row in points], 0, 1),
        'last_executor_to_collected_and_sorted': percentiles(points, 3, 4),
        'driver_encoding': percentiles(points, 4, 5),
        'publish_to_ack': percentiles(points, 5, 6),
        **test.redis_write_latency('live', first_ms),
    }


def measure(test, project, speed, decision_changelog=False):
    topic = test.run_id + '-feedback'
    feedback_name, daily_name = test.run_id + '-feedback', test.run_id + '-daily'
    create_topics(test.bootstrap, [NewTopic(topic, 2, 1, config=event_topic_configs(1))])
    test.publish('warm', 1_000_000)
    decision_stage = 'bundled' if test.bundled else 'decision'
    stage_options = {decision_stage: ['--decision-changelog']} if decision_changelog else None
    with test.workers('live', stage_options=stage_options) as (workers, _), service(test, feedback_name, [
        '--feedback-stage', 'ingest', '--run-id', test.run_id, '--topic', topic, '--continuous', '--trigger', '2 seconds',
    ]) as feedback:
        test.wait(workers, 'live', test.warm, timeout=420)
        started = time.time_ns() // 1_000_000
        with service(test, daily_name, [f'/state/daily/{test.run_id}'], service_name='daily') as daily:
            names = [f'{test.run_id}-live-{name}' for name in workers] + [feedback_name, daily_name]
            stop = Event()
            with ThreadPoolExecutor(max_workers=1) as pool:
                sampling = pool.submit(collect_resources, project, names, test.run_id, stop)
                try:
                    with acknowledged_producer(test.bootstrap) as producer:
                        for row in feedback_fixture():
                            send_record(producer, topic, key=row['log_id'].encode(),
                                          value=json.dumps(row).encode(), timeout=12)
                    test.publish('workload', speed)
                    progress = test.wait(workers, 'live', test.warm + test.size, timeout=420)
                    finished = time.time_ns() // 1_000_000
                    if feedback.poll() is not None:
                        raise RuntimeError(f'Feedback stopped, see {feedback_name}.log')
                finally:
                    stop.set()
                samples = sampling.result()
            daily.wait(timeout=420)
            if daily.returncode:
                raise RuntimeError(f'Daily batch failed, see {daily_name}.log')
            daily_result, = markers((test.folder / f'{daily_name}.log').read_text(
                encoding='utf-8', errors='replace'), 'DAILY_OK ')
            daily_result['wall_seconds_from_launch'] = round((time.time_ns() // 1_000_000 - started) / 1000, 3)
        if 'FEEDBACK_COMMITTED' not in (test.folder / f'{feedback_name}.log').read_text(
                encoding='utf-8', errors='replace'):
            raise RuntimeError('Feedback did not commit')
    after_ms = min(row[2] for row in read_topic(test.actions, test.bootstrap) if row[2] >= started)
    measured = [row for row in samples if row['daily_running'] and row['timestamp_ms'] <= finished]
    if not measured:
        raise RuntimeError('No simultaneous sample captured with the daily batch running')
    return {
        'run_id': test.run_id, 'delta_interval': test.trigger, 'bundled': test.bundled,
        'resources': {key: max(row[key] for row in measured)
                      for key in ('memory_bytes', 'spark_memory_bytes', 'disk_bytes')},
        'samples': samples, 'overlap_samples': len(measured), 'daily': daily_result, 'feedback_sent': len(feedback_fixture()),
        'delta_commits': storage_requests(test, project, after_ms),
        'latency_breakdown': latency_breakdown(test, after_ms),
        'stream': test.summarize(speed, progress), 'integrity': compare_sinks(test, timeout=240),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', nargs='+', choices=('split30', 'group30', 'group60', 'direct30'),
                        default=['split30', 'group30', 'group60'])
    parser.add_argument('--speed', type=int, default=2)
    parser.add_argument('--ports', nargs=2, type=int, default=[39430, 36596])
    parser.add_argument('--restart-only', action='store_true')
    parser.add_argument('--daily-cpus', type=float, help='Optional CPU quota for the concurrent daily container')
    parser.add_argument('--daily-snapshot-partitions', type=int,
                        help='Optional Delta snapshot partition count for the daily worker')
    parser.add_argument('--decision-changelog', action='store_true',
                        help='Use Spark RocksDB changelog checkpointing for the decision worker')
    args = parser.parse_args()
    folder = ROOT / 'data/data-05-concurrent' / f'concurrent-{uuid4().hex[:8]}'
    folder.mkdir(parents=True)
    print(f'Reports: {folder}', flush=True)
    env = {**os.environ, 'DATA06_KAFKA_PORT': str(args.ports[0]), 'DATA06_REDIS_PORT': str(args.ports[1])}
    if args.daily_cpus is not None and args.daily_cpus <= 0:
        parser.error('--daily-cpus must be positive')
    if args.daily_snapshot_partitions is not None and args.daily_snapshot_partitions <= 0:
        parser.error('--daily-snapshot-partitions must be positive')
    compose = configure(folder, env, args.daily_cpus, args.daily_snapshot_partitions)
    if not args.restart_only:
        seed_cache(f'{folder.name}_dailyivy', 'mlo-data09-ivy', '.', 'mlo-data09-local:latest')
    docker('volume', 'create', f'{folder.name}_state')
    docker('run', '--rm', '--network', 'none',
           '--mount', 'type=volume,source=mlo-data06-state-v42_state,target=/from,readonly',
           '--mount', f'type=volume,source={folder.name}_state,target=/to', '--entrypoint', '/bin/sh',
           'mlo-data06-split-spark:4.2.0', '-ec', 'cp -a /from/ivy /to/ivy')
    try:
        subprocess.run(compose + ['up', '-d', '--wait', 'kafka', 'redis', 'store', 's3-proxy'],
                       cwd=ROOT, env=env, check=True, timeout=180)
        bootstrap = f'127.0.0.1:{args.ports[0]}'
        if args.restart_only:
            from verify_late_batches import fixture
            from verify_spark_decision_state import check_case

            rows = fixture()
            test = Workload(folder, 'restart', '2 seconds', 0, len(rows), compose=compose,
                            bootstrap=bootstrap, environment=env, decision_publisher='driver', redis_direct=True)
            result, _, _ = check_case(test, rows, 100)
            (folder / 'verification.json').write_text(json.dumps({'complete': True, **result}, indent=2),
                                                       encoding='utf-8')
            print(json.dumps(result), flush=True)
            return
        source = ROOT / 'data/data-04-user-sample-2pct/2019-Nov-sample.parquet'
        window, warm, size = read_window(source, folder)
        report = {'complete': False, 'window_utc': window, 'events': size, 'warmup': warm,
                  'speed': args.speed, 'daily_cpus': args.daily_cpus,
                  'daily_snapshot_partitions': args.daily_snapshot_partitions,
                  'decision_changelog': args.decision_changelog, 'runs': {}}
        for name in args.cases:
            print(f'Running {name}', flush=True)
            interval = '60 seconds' if name.endswith('60') else '30 seconds'
            direct = name == 'direct30'
            redis_compose = (compose + ['-f', str(Path(__file__).with_name('compose.redis-direct.yaml'))]
                             if direct else None)
            test = Workload(folder, name, interval, warm, size, name.startswith('group'), compose=compose,
                            bootstrap=bootstrap, environment=env, decision_publisher='driver',
                            redis_direct=direct, redis_compose=redis_compose)
            report['runs'][name] = measure(test, folder.name, args.speed, args.decision_changelog)
            report['complete'] = len(report['runs']) == len(args.cases)
            (folder / 'verification.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(f'Completed {name}', flush=True)
    finally:
        subprocess.run(compose + ['stop', 'kafka', 'redis', 's3-proxy', 'store'],
                       cwd=ROOT, env=env, check=True, timeout=80)


if __name__ == '__main__':
    main()
