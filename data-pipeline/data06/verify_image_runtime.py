"""Offline image check; never connects to Kafka, Redis, PostgreSQL or object storage."""
import argparse
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path('/opt/data06')
MODULES = (
    'delta_paths', 'checkpoint_paths', 'delta_contract', 'stream', 'refined',
    'spark_decision', 'feedback', 'feedback_storage', 'recover_redis', 'bootstrap_redis',
    'redis_kafka', 'redis_recovery_ready', 'session_feature_tables', 'migrate_session_feature',
    'reco.replay_parquet', 'reco.replay_status', 'reco.replay_boundaries',
    'reco.replay_resume', 'reco.replay_control', 'libs.features.redis_purchase_inputs',
)
EXPECTED = {'redis': '7.4.1', 'confluent-kafka': '2.16.1', 'prometheus-client': '0.24.1',
            'numpy': '2.2.6', 'pandas': '2.2.3', 'pyarrow': '26.0.1',
            'protobuf': '6.33.5', 'delta-spark': '4.4.1'}


def check_launcher():
    with tempfile.TemporaryDirectory(prefix='image-launch-') as directory:
        folder = Path(directory)
        shim = folder / 'python3'
        shim.write_text('''#!/bin/bash
set -eu
if [[ "${1-}" == "-u" && "${2-}" == "-m" && "${3-}" == "reco.replay_parquet" ]]; then
 exec "$IMAGE_TEST_PYTHON" -c 'import sys,json; print(json.dumps(sys.argv[1:]))' "$@"
fi
exec "$IMAGE_TEST_PYTHON" "$@"
''', encoding='utf8')
        shim.chmod(0o700)
        env = {**os.environ, 'PATH': str(folder) + ':' + os.environ['PATH'],
               'IMAGE_TEST_PYTHON': sys.executable, 'RUN_ID': 'image-check',
               'ACTION_TOPIC': 'not-connected', 'KAFKA_BOOTSTRAP_SERVERS': 'not-connected:9092',
               'DATA06_REPLAY_SPEED': '10', 'DATA06_REPLAY_OPERATOR_CONTROL': '1',
               'DATA06_REPLAY_START_UTC': '2019-11-01T00:00:00Z',
               'DATA06_REPLAY_END_UTC': '2019-11-01T06:00:00Z'}
        result = subprocess.run(['bash', str(ROOT / 'scripts/start_long_replay.sh')],
                                env=env, text=True, capture_output=True, check=True)
        args = json.loads(result.stdout)
        assert '--operator-control' in args and '--no-day-pause' in args
        assert args[args.index('--start') + 1] == env['DATA06_REPLAY_START_UTC']
        assert args[args.index('--end') + 1] == env['DATA06_REPLAY_END_UTC']
        return {'speed': args[args.index('--speed') + 1], 'operator_control': True,
                'bounded_window': True, 'actual_producer_started': False}


def check_entrypoints(consumer=True):
    expected = {
        'stream': ('spark_session',),
        'refined': ('main', 'decision_worker', 'spark_decision_worker'),
        'spark_decision': ('decisions',),
        'redis_kafka': ('consume',),
    }
    if consumer:
        expected.update(live_recovery=('restore_state', 'ordered_records'), live_decision=('main', 'run_once'))
    elif any((ROOT / filename).exists() for filename in ('live_recovery.py', 'live_decision.py')):
        raise RuntimeError('Consumer-only modules leaked into Spark image')
    for name, functions in expected.items():
        module = importlib.import_module(name)
        for function in functions:
            if not callable(getattr(module, function, None)):
                raise RuntimeError(f'Missing image entry point: {name}.{function}')
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spark-delta', action='store_true')
    args = parser.parse_args()
    result = {'imports': [], 'versions': {}, 'external_service_connections': 0,
              'actual_replay_started': False, 'launcher': check_launcher()}
    for module in MODULES:
        importlib.import_module(module)
        result['imports'].append(module)
    result['entrypoints'] = check_entrypoints(not args.spark_delta)
    for name, expected in EXPECTED.items():
        actual = importlib.metadata.version(name)
        assert actual == expected, (name, actual, expected)
        result['versions'][name] = actual
    for name in ('start_replay.sh', 'start_rehearsal.sh', 'start_long_replay.sh'):
        path = ROOT / 'scripts' / name
        assert b'\r\n' not in path.read_bytes()
        subprocess.run(['bash', '-n', str(path)], check=True)
    for module in ('reco.replay_parquet', 'reco.replay_control', 'reco.replay_resume'):
        subprocess.run([sys.executable, '-m', module, '--help'], check=True, stdout=subprocess.DEVNULL)
    import pyarrow as pa
    import pyarrow.parquet as pq
    with tempfile.TemporaryDirectory(prefix='image-parquet-') as directory:
        path = Path(directory) / 'sample.parquet'
        pq.write_table(pa.table({'event_id': ['image-check:0', 'image-check:1']}), path)
        assert pq.read_table(path)['event_id'].to_pylist() == ['image-check:0', 'image-check:1']
        result['parquet_roundtrip_rows'] = 2
    result['runtime_sha256'] = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                                for path in sorted(ROOT.rglob('*.py')) if '__pycache__' not in str(path)}
    if args.spark_delta:
        from stream import spark_session
        spark = spark_session('offline-data-pipeline-image-check')
        try:
            assert spark.version == '4.2.0'
            assert spark.conf.get('spark.sql.session.timeZone') == 'UTC'
            loader = spark._jvm.java.lang.Thread.currentThread().getContextClassLoader()
            result['java_classes'] = [loader.loadClass(name).getName() for name in (
                'io.delta.sql.DeltaSparkSessionExtension',
                'org.apache.spark.sql.kafka010.KafkaSourceProvider',
                'org.apache.hadoop.fs.s3a.S3AFileSystem')]
            with tempfile.TemporaryDirectory(prefix='image-delta-') as directory:
                spark.createDataFrame([('a', 1), ('b', 2)], 'event_id string, value int').write.format('delta').save(directory + '/table')
                rows = spark.read.format('delta').load(directory + '/table').orderBy('event_id').collect()
                assert [(r.event_id, r.value) for r in rows] == [('a', 1), ('b', 2)]
                result['delta_roundtrip_rows'] = len(rows)
                result['delta_version'] = 0
            result['spark_version'] = spark.version
            result['java_version'] = spark._jvm.java.lang.System.getProperty('java.version')
        finally:
            spark.stop()
    print('IMAGE_RUNTIME_VERIFIED ' + json.dumps(result, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
