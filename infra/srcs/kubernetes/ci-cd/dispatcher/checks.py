"""Validate changed inputs and run offline checks before the first image build."""
import json
from pathlib import Path
import subprocess
import sys

import yaml

CI = Path('infra/srcs/kubernetes/ci-cd')


def python(*args):
    subprocess.run([sys.executable, '-B', *args], check=True)


def validate_files(paths):
    # Files are paths from git diff, never interpolated into shell commands.
    for path in paths:
        file = Path(path)
        if not file.is_file() or file.is_symlink():
            continue
        if file.suffix == '.py':
            compile(file.read_bytes(), path, 'exec')
        elif file.suffix in ('.yaml', '.yml'):
            list(yaml.safe_load_all(file.read_text(encoding='utf8')))
        elif file.suffix == '.json':
            json.loads(file.read_text(encoding='utf-8-sig'))
        elif file.suffix == '.sh':
            subprocess.run(['bash', '-n', '--', path], check=True)


def main():
    plan = json.loads(Path('.ci-results/plan.json').read_text(encoding='utf8'))
    checks = set(plan['ci']['checks'])
    changed = set(plan['files']) - set(plan['ignored'])
    validate_files(changed | set(plan.get('validate_carried_manifests', ())))
    if not checks and not plan['ci']['validate_manifests']:
        return
    python(CI / 'config/versions.py')
    for suite in ('config', 'dispatcher', 'build'):
        python('-m', 'unittest', 'discover', '-s', CI / suite / 'tests')
    if 'live-spark-decision' in checks:
        python('-m', 'unittest', 'infra.test.live_decision_test')
    if checks & {'spark', 'spark-decision', 'redis-consumer', 'day-close', 'data-pipeline'}:
        for test in ('checkpoint_paths', 'delta_paths', 'spark_memory', 'quality_summary'):
            python('-m', 'unittest', 'discover', '-s', 'data-pipeline/tests', '-p', f'test_{test}.py')
    if 'spark' in checks:
        for test in ('feedback_storage', 'bronze_feedback_storage'):
            python('-m', 'unittest', 'discover', '-s', 'data-pipeline/tests', '-p', f'test_{test}.py')
    if checks & {'airflow', 'airflow-task', 'ml'}:
        python('-m', 'unittest', 'mlops.checks.test_replay_training')
    if 'airflow-task' in checks:
        python('-m', 'pip', 'install', '--disable-pip-version-check', '--quiet',
               'botocore==1.44.23', 'redis==7.4.1', 'fakeredis[lua]==2.41.0', 'lupa==2.9')
        python('-m', 'unittest', 'mlops.checks.test_replay_daily')
    if checks & {'monitoring', 'redis-consumer'}:
        python('-m', 'pip', 'install', '--disable-pip-version-check', '--quiet',
               'confluent-kafka==2.16.1')
        python('-m', 'unittest', 'infra.test.redis_lag_test')


if __name__ == '__main__':
    main()
