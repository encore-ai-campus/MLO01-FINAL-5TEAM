"""Prepare RustFS read grants offline. Only explicit --start submits a replay Job."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml


def prepare(data, run, expected):
    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', expected) or run['RUN_ID'] != expected:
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


def launch(options):
    """Generate the review copy before any optional Kubernetes submission."""
    from infra.srcs.support.rustfs.fallback_read_policy import SID, extend_daily_policy, extend_policy

    run_id = options.run_id
    job = long_job(options.long_job, run_id) if options.long_job else None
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
    submit(run_id, job)


def submit(run_id, job):
    kube = ['kubectl', '-n', 'default', '--request-timeout=20s']

    def read(name):
        return json.loads(subprocess.check_output(kube + ['get', 'configmap', name, '-o', 'json']))['data']

    config = run_id + '-run' if job else 'redis-consumer-run'
    run = read(config)
    if run.get('RUN_ID') != run_id:
        raise ValueError('Replay ConfigMap ID mismatch')
    if job is None:
        job = prepare(read('replay-template'), run, run_id)
    else:
        job['spec']['template']['spec']['containers'][0].setdefault('env', []).append(
            {'name': 'RUN_ID', 'value': run_id})
    subprocess.run(kube + ['create', '-f', '-'], input=json.dumps(job).encode(), check=True)


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('run_id')
    parser.add_argument('--policy', type=Path, required=True, help='Reviewed current serving policy JSON')
    parser.add_argument('--long-job', type=Path, help='Reviewed run-specific long replay YAML')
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
