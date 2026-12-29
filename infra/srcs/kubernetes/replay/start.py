"""Prepare RustFS read grants offline. Only explicit --start submits a replay Job."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml


def retraining_end(speed):
    """Keep the demo clock running for five real hours after the Dec 1 UTC boundary."""
    if speed not in ('10', '15'):
        raise ValueError('Expected retraining speed 10 or 15')
    return datetime(2019, 12, 1, tzinfo=timezone.utc) + timedelta(hours=5 * int(speed))


def _set_producer_end(producer, end):
    command = producer.get('command', [])
    args = producer.setdefault('args', [])
    tokens = command + args
    if tokens and tokens[0] in ('bash', '/bin/bash'):
        tokens = tokens[1:]
    if tokens in (['/opt/data06/scripts/start_rehearsal.sh'],
                  ['/opt/data06/scripts/start_replay.sh', 'rehearsal']):
        producer['env'].append({'name': 'DATA06_REPLAY_END_UTC', 'value': end})
        return
    if not tokens or Path(tokens[0]).name not in ('python', 'python3'):
        raise ValueError('Expected a reviewed replay rehearsal or Python producer')
    module = tokens[2:] if tokens[1:2] == ['-u'] else tokens[1:]
    if module[:2] != ['-m', 'reco.replay_parquet'] or '--remote-control' not in module:
        raise ValueError('Retraining requires replay_parquet with remote day boundaries')
    flags = {arg.split('=', 1)[0] for arg in module if arg.startswith('--')}
    if flags & {'--end', '--speed', '--no-day-pause', '--max-events', '--'}:
        raise ValueError('Conflicting retraining replay arguments')
    if '--replay-run-id' not in flags:
        args.extend(['--replay-run-id', '$(RUN_ID)'])
    args.extend(['--end', end])


def configure_retraining(job, speed):
    """Pin the selected demo window on the new Job only, never on shared configuration."""
    end = retraining_end(speed).strftime('%Y-%m-%dT%H:%M:%SZ')
    producer = job['spec']['template']['spec']['containers'][0]
    env = producer.setdefault('env', [])
    if any(item['name'] in ('DATA06_REPLAY_SPEED', 'DATA06_REPLAY_END_UTC') for item in env):
        raise ValueError('Conflicting retraining replay environment')
    _set_producer_end(producer, end)
    env.append({'name': 'DATA06_REPLAY_SPEED', 'value': speed})


def prepare(data, run, expected):
    if (not re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', expected)
            or expected in ('base', 'current') or run['RUN_ID'] != expected):
        raise ValueError('Unexpected replay ID')
    job = yaml.safe_load(data['job.yaml'])
    original = yaml.safe_load(Path(__file__).with_name('job.yaml').read_bytes())
    image = data['image']
    if not re.fullmatch(r'seonghyeonjo2/final-project:data06-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}', image):
        raise ValueError('Invalid replay image')
    original['spec']['template']['spec']['containers'][0]['image'] = image
    if original != job:
        raise ValueError('Unexpected replay command, image or configuration')
    for entry in job['spec']['template']['spec']['containers'][0]['env']:
        ref = entry['valueFrom']['configMapKeyRef']
        if ref['name'] == 'redis-consumer-run':
            value = run[ref['key']]
            if not value:
                raise ValueError('Empty replay setting')
            del entry['valueFrom']
            entry['value'] = value
    job['metadata']['annotations'] = {'team5.io/run-id': expected}
    return job


def long_job(path, run_id):
    """Use the reviewed full replay Job, including its original init containers."""
    job = yaml.safe_load(path.read_bytes())
    meta = job['metadata']
    spec = job['spec']
    expected = 'event-replay-' + run_id
    if (job.get('apiVersion') != 'batch/v1' or job.get('kind') != 'Job'
            or meta.get('namespace', 'default') != 'default'
            or meta.get('name') != expected or len(expected) > 63
            or any(k in meta for k in ('uid', 'resourceVersion', 'ownerReferences', 'generateName'))
            or 'status' in job or spec.get('parallelism', 1) != 1 or spec.get('completions', 1) != 1):
        raise ValueError('Expected a fresh default/event-replay-<run-id> Job')
    containers = spec['template']['spec']['containers']
    ref = {'configMapRef': {'name': run_id + '-run'}}
    if (len(containers) != 1 or containers[0]['name'] != 'producer'
            or containers[0].get('envFrom') != [ref]):
        raise ValueError('Expected one producer using the run-specific ConfigMap')
    producer = containers[0]
    if any(v['name'] == 'RUN_ID' for v in producer.get('env', [])):
        raise ValueError('Conflicting RUN_ID override')
    args = producer.get('command', []) + producer.get('args', [])
    for i, arg in enumerate(args):
        if arg == '--replay-run-id' or arg.startswith('--replay-run-id='):
            if arg == '--replay-run-id' and i + 1 == len(args):
                raise ValueError('Missing replay argument')
            value = args[i + 1] if arg == '--replay-run-id' else arg.split('=', 1)[1]
            if value not in (run_id, '$(RUN_ID)'):
                raise ValueError('Conflicting replay argument')
    if meta.setdefault('annotations', {}).setdefault('team5.io/run-id', run_id) != run_id:
        raise ValueError('Conflicting replay annotation')
    return job


def _write_review(candidate, path):
    output = json.dumps(candidate, indent=2) + '\n'
    if path:
        with path.open('x', encoding='utf-8') as handle:
            handle.write(output)
    else:
        sys.stdout.write(output)


def _review_job(options):
    job = long_job(options.long_job, options.run_id) if options.long_job else None
    if options.retraining_speed:
        end_day = retraining_end(options.retraining_speed).date() - timedelta(days=1)
        if (job is None or not options.start_date or options.start_date > '2019-11-30'
                or options.end_date != end_day.isoformat()):
            raise ValueError(f'Retraining requires --long-job and daily coverage from Nov 30 through {end_day}')
        configure_retraining(job, options.retraining_speed)
    return job


def launch(options):
    """Generate the review copy before any optional Kubernetes submission."""
    from infra.srcs.support.rustfs.fallback_read_policy import SID, extend_daily_policy, extend_policy

    run_id = options.run_id
    job = _review_job(options)
    current = json.loads(options.policy.read_text(encoding='utf-8-sig'))
    if not isinstance(current, dict) or not current.get('Statement'):
        raise ValueError('Supply a non-empty reviewed serving policy')
    if options.version:
        if options.end_date is not None or options.revision is not None:
            raise ValueError('Standalone publication takes only --version')
        candidate = extend_policy(current, run_id, options.version)
    else:
        if not options.end_date:
            raise ValueError('Specify the inclusive UTC --end-date')
        revision = 1 if options.revision is None else options.revision
        candidate = extend_daily_policy(current, run_id, options.start_date, options.end_date, revision)

    if not options.start:
        _write_review(candidate, options.output)
        return

    # A local snapshot is not proof of live access. Never write RustFS policy here.
    def managed_keys(policy):
        return {key for entry in policy['Statement'] if entry.get('Sid') == SID
                for key in entry['Resource']}

    if managed_keys(candidate) - managed_keys(current):
        raise ValueError('Generate and review the missing grants before starting the replay')
    submit(run_id, job, options.retraining_speed, delta_root=options.delta_state_root)


def workload(root, run_id):
    """Read the approved delta-state mount, never a caller-selected input filename."""
    if not root or not root.is_absolute() or not root.is_dir():
        raise ValueError('Supply the absolute --delta-state-root mount for the template Job')
    relative = f'releases/{run_id}/workload.parquet'
    path = root / relative
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size < 12:
        raise ValueError('Missing, redirected or empty replay workload')
    with path.open('rb') as source:
        header = source.read(4)
        source.seek(-8, 2)
        size = int.from_bytes(source.read(4), 'little')
        if header != b'PAR1' or source.read(4) != header or not 0 < size <= source.tell() - 12:
            raise ValueError('Invalid Parquet header or footer')
    return relative


def checked_template(kube, run, run_id, root):
    # Use the same contract as the CD cutover check, from this trusted checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci-cd/argocd'))
    try:
        import external_refs as refs
    finally:
        sys.path.pop(0)

    def get(kind, name):
        obj = json.loads(subprocess.check_output(kube + ['get', kind, name, '-o', 'json']))
        if obj.get('metadata', {}).get('deletionTimestamp'):
            raise ValueError('Replay resource is being deleted')
        return obj

    data = get('configmap', 'replay-template')['data']
    job = prepare(data, run, run_id)
    refs.job_template('replay', data)
    maps = {name: get('configmap', name)['data'] for name in
            (*refs.RUN_MAPS, 'airflow-training', 'pipeline-config')}
    if maps['redis-consumer-run'] != run or get('pvc', 'delta-state')['status']['phase'] != 'Bound':
        raise ValueError('Replay settings changed or delta-state not bound')
    brokers = refs.consumer_brokers(get('deployment', 'redis-consumer'), maps)
    evidence = dict(replay_run_id=run_id, workload_path=workload(root, run_id))
    refs.job_dependencies({'replay': data['image']}, maps, evidence, run_id, brokers)
    # Verify the actual read-only subPath too, before a producer can emit any events.
    pod = job['spec']['template']['spec']
    producer, = pod['containers']
    pod['initContainers'] = [dict(
        name='verify-replay-input', image=data['image'], imagePullPolicy=producer['imagePullPolicy'],
        env=[dict(name='RUN_ID', value=run_id)], volumeMounts=producer['volumeMounts'],
        resources=producer['resources'], command=['python3', '-B', '-c',
            'import pyarrow.parquet as pq; pq.ParquetFile("/input/events.parquet").metadata'])]
    return job


def submit(run_id, job, retraining_speed=None, *, delta_root=None):
    kube = ['kubectl', '-n', 'default', '--request-timeout=20s']

    def read(name):
        return json.loads(subprocess.check_output(kube + ['get', 'configmap', name, '-o', 'json']))['data']

    config = run_id + '-run' if job else 'redis-consumer-run'
    run = read(config)
    if run.get('RUN_ID') != run_id:
        raise ValueError('Replay ConfigMap ID mismatch')
    if retraining_speed and run.get('DATA06_REPLAY_SPEED') != retraining_speed:
        raise ValueError('Replay ConfigMap speed mismatch')
    if job is None:
        job = checked_template(kube, run, run_id, delta_root)
    else:
        job['spec']['template']['spec']['containers'][0].setdefault('env', []).append(
            {'name': 'RUN_ID', 'value': run_id})
    subprocess.run(kube + ['create', '-f', '-'], input=json.dumps(job).encode(), check=True)


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('run_id')
    parser.add_argument('--policy', type=Path, required=True, help='Reviewed current serving policy JSON')
    parser.add_argument('--delta-state-root', type=Path, help='Absolute delta-state mount for template --start')
    parser.add_argument('--long-job', type=Path, help='Reviewed run-specific long replay YAML')
    parser.add_argument('--retraining-speed', choices=('10', '15'),
                        help='Only for the November retraining rehearsal. Match the run ConfigMap speed.')
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument('--start-date', help='First UTC day of day-close publication')
    scope.add_argument('--version', action='append', help='Standalone publication version (repeatable)')
    parser.add_argument('--end-date', help='Last UTC day, inclusive')
    parser.add_argument('--revision', type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--output', type=Path, help='New review JSON file (default: stdout)')
    mode.add_argument('--start', action='store_true', help='Create Job only after separate policy review and application')
    return parser.parse_args(argv)


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
    launch(parse_args(sys.argv[1:]))
