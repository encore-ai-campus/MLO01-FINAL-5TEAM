"""Review offline. Only --new-run --start can add missing Airflow grants before Job creation."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml

KUBE = ['kubectl', '-n', 'default', '--request-timeout=20s']
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci-cd/argocd'))
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / 'data-pipeline/data06'))


def retraining_end(speed):
    """Keep the demo clock running for seven real hours after the Dec 1 UTC boundary."""
    if speed not in ('10', '15'):
        raise ValueError('Expected retraining speed 10 or 15')
    return datetime(2019, 12, 1, tzinfo=timezone.utc) + timedelta(hours=7 * int(speed))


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


BACKLOG = 'TEAM5_BATCH_BACKLOG_CHECK'
SPLIT = 'TEAM5_SPLIT_TRAINING'
SHORT_START = '2019-11-26T23:50:00Z'
ROOT = '/opt/airflow/shared/retraining'


def split_settings(run_id):
    if (not re.fullmatch('[a-z0-9][a-z0-9-]{0,48}[a-z0-9]|[a-z0-9]', run_id)
            or run_id in RESERVED):
        raise ValueError('Invalid split replay identity')
    catalog = f'{ROOT}/exports/{run_id}'
    materials = f'{catalog}/_ml/{run_id}/HH/materials.json'
    return dict(TRAINING_SOURCE=ROOT + '/input/nov-full-20261212',
                ML_REPLAY_AUTO_EXPORT='1', ML_REQUIRE_CUTOFF_MANIFESTS='1',
                ML_REPLAY_COLLECT_CONFIG=f'{ROOT}/plans/{run_id}.json',
                ML_REPLAY_CATALOG_ROOT=catalog, ML_REPLAY_MATERIALS_PATH=materials,
                ML_REPLAY_MATERIALS_SHA256_PATH=materials + '.sha256')


def split_producer(job):
    producer = job['spec']['template']['spec']['containers'][0]
    tokens = producer.get('command', []) + producer.get('args', [])
    if (any(arg.split('=', 1)[0] == '--start' for arg in tokens)
            or any(v['name'] == 'DATA06_REPLAY_START_UTC' for v in producer['env'])):
        raise ValueError('Conflicting split replay start')
    if 'reco.replay_parquet' in tokens:
        producer['args'].extend(['--start', SHORT_START])


def check_split(kube, current, expected):
    if 'TRAINING_SOURCE' not in expected:
        if current.get('TRAINING_SOURCE'):
            raise ValueError('Existing training history must not carry over')
        return
    config = read_object(kube, 'configmap', 'airflow-config')['data']
    if config.get('ML_RETRAINING_OUTPUT_ROOT') != ROOT:
        raise ValueError('Confirm the shared retraining output root first')
    managed = set(expected) - {'REPLAY_RUN_ID', 'REPLAY_FIRST_CUTOFF_UTC', 'REPLAY_INTERVAL_HOURS'}
    if any(current[k] != expected[k] for k in managed.intersection(current)):
        raise ValueError('Existing export settings conflict with the new run')
    if {'ML_EXPECTED_TRAINING_SOURCE', 'ML_EXPECTED_COLLECT_CONFIG'} & current.keys():
        raise ValueError('Publisher pins belong to the DAG')


RESERVED = ('base', 'current', 'nov-full-20261212', 'redis-consumer')


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate backlog report field')
    return result


def replay_speed(run_id, report):
    """Read only the reviewed, run-specific simultaneous-batch measurement."""
    if report is None:
        return '10'
    record = json.loads(report, object_pairs_hook=unique_fields)
    expected = {'run_id': run_id, 'check': 'simultaneous-batch-backlog', 'speed': 15}
    if not isinstance(record, dict) or not expected.items() <= record.items():
        raise ValueError('Unexpected backlog report scope')
    if type(record.get('passed')) is not bool or set(record) != set(expected) | {'passed'}:
        raise ValueError('Invalid backlog result')
    return '15' if record['passed'] else '10'


def pinned_report(options, report):
    source = read_object(KUBE, 'configmap', options.run_id + '-run')
    if source.get('immutable') is not True or source['data']['RUN_ID'] != options.run_id:
        raise ValueError('Expected an immutable matching new run')
    if source['data'].get(SPLIT) != ('1' if options.split_training else None):
        raise ValueError('Split training mode differs from reviewed source')
    pinned = source['data'].get(BACKLOG)
    if report is not None and replay_speed(options.run_id, report) != replay_speed(options.run_id, pinned):
        raise ValueError('Reviewed backlog result changed')
    return pinned


def validate_split_options(options):
    if not options.split_training:
        return
    if not (options.output or options.sync_owner or options.start):
        raise ValueError('Use --output to review split settings and plan')
    if not options.new_run:
        raise ValueError('Split training requires --new-run')
    if not options.start_date or options.start_date > '2019-11-26':
        raise ValueError('Cover the first split replay day in the policy')
    split_settings(options.run_id)


def select_new_run(options):
    validate_split_options(options)
    if not options.new_run:
        if options.backlog_report:
            raise ValueError('Backlog report requires --new-run')
        return
    if options.run_id in RESERVED:
        raise ValueError('Reserved replay identity')
    if not options.long_job or not options.start_date:
        raise ValueError('New linking requires the November retraining rehearsal')
    report = options.backlog_report.read_text(encoding='utf-8-sig') if options.backlog_report else None
    if options.start or options.sync_owner is not None:
        report = pinned_report(options, report)
    speed = replay_speed(options.run_id, report)
    if options.retraining_speed not in (None, speed):
        raise ValueError('Explicit speed conflicts with the new run backlog check')
    options.retraining_speed = speed
    if options.end_date is None:
        options.end_date = (retraining_end(speed).date() - timedelta(days=1)).isoformat()
    return report


def _review_job(options):
    job = long_job(options.long_job, options.run_id) if options.long_job else None
    if options.retraining_speed:
        end_day = retraining_end(options.retraining_speed).date() - timedelta(days=1)
        if (job is None or not options.start_date or options.start_date > '2019-11-30'
                or options.end_date != end_day.isoformat()):
            raise ValueError(f'Retraining requires --long-job and daily coverage from Nov 30 through {end_day}')
        configure_retraining(job, options.retraining_speed)
        if options.split_training:
            split_producer(job)
    return job


def write_review_files(options, run_id, report, candidate):
    grants = None
    if options.retraining_speed:
        from infra.srcs.support.rustfs import airflow_replay
        if not options.output:
            raise ValueError('Use --output for separate serving and Airflow policies')
        airflow_path = Path(str(options.output) + '.airflow-policy.json')
        for path in (options.output, airflow_path):
            if path.exists():
                raise FileExistsError(path)
        grants = airflow_replay.policy(run_id, retraining_end(options.retraining_speed))
    review_link(options, run_id, report)
    if grants is not None:
        _write_review(grants, airflow_path)
    _write_review(candidate, options.output)


def launch(options):
    """Generate the review copy before any optional Kubernetes submission."""
    from infra.srcs.support.rustfs.fallback_read_policy import SID, extend_daily_policy, extend_policy

    run_id = options.run_id
    report = select_new_run(options)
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

    if not options.start and options.sync_owner is None:
        write_review_files(options, run_id, report, candidate)
        return

    review_link(options, run_id, report)
    # Serving permissions still require separate review. Never write the serving policy here.
    def managed_keys(policy):
        return {key for entry in policy['Statement'] if entry.get('Sid') == SID
                for key in entry['Resource']}

    if managed_keys(candidate) - managed_keys(current):
        raise ValueError('Generate and review the missing grants before starting the replay')
    if options.sync_owner:
        sync_new(KUBE, run_id, options.retraining_speed, options.sync_owner)
        return
    submit(run_id, job, options.retraining_speed, delta_root=options.delta_state_root,
           linked=options.new_run)


def review_link(options, run_id, report):
    if options.sync_owner is not None and (not options.new_run or not options.sync_owner.strip()):
        raise ValueError('Supply --new-run and the active lock owner')
    if options.new_run and options.output:
        settings = dict(RUN_ID=run_id, DATA06_REPLAY_SPEED=options.retraining_speed)
        if options.split_training:
            settings.update(TEAM5_SPLIT_TRAINING='1', DATA06_REPLAY_START_UTC=SHORT_START)
            _write_review(split_settings(run_id), Path(str(options.output) + '.airflow-settings.json'))
            plan = dict(replay_run_id=run_id, start=SHORT_START, auto_plan=True)
            _write_review(plan, Path(str(options.output) + '.plan.json'))
        if report is not None:
            settings[BACKLOG] = json.dumps(json.loads(report), sort_keys=True)
        _write_review(settings, Path(str(options.output) + '.run-settings.json'))
        _write_review(consumer_patch(run_id), Path(str(options.output) + '.redis-patch.json'))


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
    consumer = get('deployment', 'redis-consumer')
    linked = refs.linked_consumer(consumer, run_id)
    maps = {name: get('configmap', name)['data'] for name in
            (*refs.RUN_MAPS, 'airflow-training', 'pipeline-config')}
    if maps['redis-consumer-run'] != run or get('pvc', 'delta-state')['status']['phase'] != 'Bound':
        raise ValueError('Replay settings changed or delta-state not bound')
    if linked or run.get('TEAM5_REPLAY_LINK'):
        raise ValueError('Linked retraining runs require their reviewed long Job')
    brokers = refs.consumer_brokers(consumer, maps)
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


RUN_KEYS = ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'DATA06_REPLAY_SPEED',
            'DATA06_DECISION_ID_RETENTION_SECONDS', 'DATA06_STARTING_OFFSETS_JSON')
SHARED = 'redis-consumer-run'
TRAINING = 'airflow-training'
MARK = 'team5.io/replay-run'


def valid_offsets(shared):
    offsets = json.loads(shared[RUN_KEYS[5]])
    if not isinstance(offsets, dict):
        return False
    for topic in (shared['ACTION_TOPIC'], shared['REFINED_TOPIC']):
        parts = offsets.get(topic)
        if not isinstance(parts, dict) or not parts:
            return False
        if any(not k.isdecimal() or type(v) is not int or v < 0 for k, v in parts.items()):
            return False
    return True


def bindings(run_id, run, speed):
    """One explicit November rehearsal. Never infer an ID from the last completed clock."""
    if (not re.fullmatch('[a-z0-9][a-z0-9-]{0,48}[a-z0-9]|[a-z0-9]', run_id)
            or run_id in RESERVED
            or run['RUN_ID'] != run_id or run['DATA06_REPLAY_SPEED'] != speed):
        raise ValueError('Unexpected new replay identity or speed')
    if speed != replay_speed(run_id, run.get(BACKLOG)):
        raise ValueError('Unverified replay speed')
    shared = {k: run[k] for k in RUN_KEYS}
    if not all(isinstance(v, str) and v.strip() for v in shared.values()):
        raise ValueError('Missing new consumer settings')
    if not re.fullmatch('[1-9][0-9]*', shared[RUN_KEYS[4]]) or not valid_offsets(shared):
        raise ValueError('Expected retention and starting offsets for the new replay')
    from replay_policy import validate_replay_speed
    validate_replay_speed(int(speed), int(shared[RUN_KEYS[4]]))
    from infra.srcs.support.rustfs import airflow_replay
    training = airflow_replay.schedule(run_id)
    import external_refs
    if SPLIT in run:
        if run[SPLIT] != '1' or run.get('DATA06_REPLAY_START_UTC') != SHORT_START:
            raise ValueError('Unexpected split replay start')
        training.update(split_settings(run_id))
    maps = {SHARED: shared, TRAINING: training}
    external_refs.run_settings(maps, run_id, dict(replay_run_id=run_id), shared_only=True)
    shared['TEAM5_REPLAY_LINK'] = run_id
    return {SHARED: shared, TRAINING: training}


def consumer_patch(run_id):
    """Strategic merge patch for the approved GitOps rollout, never an in-place restart."""
    env = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name=SHARED, key=k))) for k in RUN_KEYS]
    template = dict(metadata=dict(annotations={MARK: run_id}),
                    spec=dict(containers=[dict(name='redis-consumer', env=env)]))
    return dict(apiVersion='apps/v1', kind='Deployment', metadata=dict(name='redis-consumer'),
                spec=dict(template=template))


def read_object(kube, kind, name):
    obj = json.loads(subprocess.check_output(kube + ['get', kind, name, '-o', 'json']))
    if obj['metadata'].get('deletionTimestamp'):
        raise ValueError('Resource is being deleted')
    return obj


def idle(kube, owner, run_id):
    import release_lock
    import job_guard
    lock = read_object(kube, 'configmap', release_lock.NAME)
    release_lock.check_owners(lock, release_lock.PIPELINE, owner)
    tasks = json.loads(subprocess.check_output(kube + ['get', 'pods', '-l', 'app=airflow-task', '-o', 'json']))
    if tasks.get('metadata', {}).get('continue') or any(
            p['status']['phase'] not in ('Succeeded', 'Failed') for p in tasks['items']):
        raise ValueError('Unfinished Airflow task')
    jobs = json.loads(subprocess.check_output(kube + ['get', 'jobs', '-o', 'json']))
    if jobs.get('metadata', {}).get('continue') or any(job_guard.pending(jobs['items'])):
        raise ValueError('Unfinished replay, recovery or batch Job')
    for job in jobs['items']:
        meta = job['metadata']
        if (meta['name'] == 'event-replay-' + run_id or meta.get('annotations', {}).get('team5.io/run-id') == run_id
                or job['spec']['template'].get('metadata', {}).get('annotations', {}).get('day-close.team5.io/run-id') == run_id):
            raise ValueError('Existing replay ID')


def check_airflow(kube, training):
    import gitops_cutover
    import policy_checks
    executor = read_object(kube, 'configmap', 'airflow-executor')['data']
    template = yaml.safe_load(executor['pod_template_file.yaml'])
    base, = template['spec']['containers']
    if base['name'] != 'base' or not gitops_cutover.airflow_env(base, ('airflow-config', TRAINING)):
        raise ValueError('Unexpected Airflow worker configuration source')
    if not policy_checks.runtime_valid(training):
        raise ValueError('Incomplete Airflow training configuration')


def new_plan(kube, run_id, speed):
    source = read_object(kube, 'configmap', run_id + '-run')
    if source.get('immutable') is not True:
        raise ValueError('Use an immutable run-specific ConfigMap')
    values = bindings(run_id, source['data'], speed)
    objects = {name: read_object(kube, 'configmap', name) for name in values}
    for name, key in [(SHARED, 'RUN_ID'), (TRAINING, 'REPLAY_RUN_ID')]:
        obj = objects[name]
        if obj.get('immutable') or obj['data'].get(key) == run_id:
            raise ValueError('Existing or immutable replay configuration')
    if {'DATA06_REDIS_GROUP_ID', 'PYTHONHOME', 'PYTHONPATH'} & objects[SHARED]['data'].keys():
        raise ValueError('Unsafe shared Redis override')
    check_split(kube, objects[TRAINING]['data'], values[TRAINING])
    check_airflow(kube, {**objects[TRAINING]['data'], **values[TRAINING]})
    return source, objects, values


def guarded_patch(kube, name, obj, values):
    meta = obj['metadata']
    ops = [dict(op='test', path='/metadata/' + k, value=meta[k]) for k in ('uid', 'resourceVersion')]
    for key, value in values.items():
        path = '/data/' + key
        ops.append(dict(op='remove', path=path) if value is None else dict(op='add', path=path, value=value))
    subprocess.run(kube + ['patch', 'configmap', name, '--type=json', '--patch-file=/dev/stdin'],
                   input=json.dumps(ops).encode(), check=True)


def sync_new(kube, run_id, speed, owner):
    """Caller holds the existing exclusive pipeline lock and has verified idle activity."""
    if not owner.strip() or owner == 'scoped-v1':
        raise ValueError('Missing deployment lock owner')
    idle(kube, owner, run_id)
    source, objects, values = new_plan(kube, run_id, speed)
    current = read_object(kube, 'deployment', 'redis-consumer')
    if (current['spec']['replicas'] != 0 or current['status'].get('replicas', 0) != 0
            or current['status'].get('observedGeneration') != current['metadata']['generation']
            or current['status'].get('terminatingReplicas')):
        raise ValueError('Drain and stop the consumer under the approved transition first')
    # Atomic reservation prevents a second attempt from replacing an existing run.
    reservation = dict(apiVersion='v1', kind='ConfigMap', immutable=True,
                       metadata=dict(name='replay-link-' + run_id),
                       data=dict(RUN_ID=run_id, SOURCE_UID=source['metadata']['uid'], SPEED=speed))
    subprocess.run(kube + ['create', '-f', '-'], input=json.dumps(reservation).encode(), check=True)
    context = (kube, owner, run_id, source, current['metadata']['generation'])
    apply_link(context, objects, values)


def check_transition(context):
    kube, owner, run_id, source, generation = context
    idle(kube, owner, run_id)
    if generation != read_object(kube, 'deployment', 'redis-consumer')['metadata']['generation']:
        raise ValueError('Consumer changed during preparation')
    if source != read_object(kube, 'configmap', run_id + '-run'):
        raise ValueError('New replay source changed')


def apply_link(context, objects, values):
    kube = context[0]
    check_transition(context)
    guarded_patch(kube, SHARED, objects[SHARED], values[SHARED])
    applied = read_object(kube, 'configmap', SHARED)
    verify_values(applied, values[SHARED])
    try:
        check_transition(context)
        guarded_patch(kube, TRAINING, objects[TRAINING], values[TRAINING])
    except (ValueError, RuntimeError, subprocess.SubprocessError, OSError):
        # A timeout does not prove that the second patch failed. Never revert over a newer write.
        check_transition(context)
        if read_object(kube, 'configmap', TRAINING) == objects[TRAINING]:
            before = {k: objects[SHARED]['data'].get(k) for k in values[SHARED]}
            guarded_patch(kube, SHARED, applied, before)
        raise
    for name, expected in values.items():
        verify_values(read_object(kube, 'configmap', name), expected)


def verify_values(obj, expected):
    if not expected.items() <= obj['data'].items():
        raise ValueError('Replay settings do not match the new run')


def verify_link(kube, run_id, run, speed):
    import external_refs
    source = read_object(kube, 'configmap', run_id + '-run')
    if source.get('immutable') is not True or source['data'] != run:
        raise ValueError('New replay source changed')
    reservation = read_object(kube, 'configmap', 'replay-link-' + run_id)
    expected = dict(RUN_ID=run_id, SOURCE_UID=source['metadata']['uid'], SPEED=speed)
    if not reservation.get('immutable') or reservation['data'] != expected:
        raise ValueError('Missing new replay reservation')
    values = bindings(run_id, run, speed)
    for name, expected in values.items():
        verify_values(read_object(kube, 'configmap', name), expected)
    training = read_object(kube, 'configmap', TRAINING)
    verify_values(training, values[TRAINING])
    check_split(kube, training['data'], values[TRAINING])
    check_airflow(kube, training['data'])
    consumer = read_object(kube, 'deployment', 'redis-consumer')
    pipeline = read_object(kube, 'configmap', 'pipeline-config')['data']
    brokers = external_refs.consumer_brokers(consumer, {'pipeline-config': pipeline})
    expected = external_refs.broker_set(pipeline[external_refs.BROKERS])
    if any(external_refs.broker_set(v) != expected for v in (brokers, run.get(external_refs.BROKERS, brokers))):
        raise ValueError('Kafka broker mismatch')
    count = consumer['spec']['replicas']
    if count != 3 or not external_refs.linked_consumer(consumer, run_id):
        raise ValueError('Expected a linked Redis fleet')
    status = consumer['status']
    if (status.get('observedGeneration') != consumer['metadata']['generation']
            or status.get('terminatingReplicas') or consumer['spec'].get('paused')
            or any(status.get(k) != count for k in ('replicas', 'updatedReplicas', 'availableReplicas', 'readyReplicas'))):
        raise ValueError('Wait for the new Redis consumer rollout')


def verify_airflow_access(kube, run_id, speed):
    from infra.srcs.support.rustfs import airflow_replay, replay_grants
    training = read_object(kube, 'configmap', TRAINING)['data']
    pending = {}
    # common_model_retraining.registration_pod overrides both AWS keys on this cluster.
    for name in replay_grants.TARGETS:
        secret = read_object(kube, 'secret', name)['data']
        try:
            denied = airflow_replay.missing(run_id, retraining_end(speed), training, secret,
                                            registration=name == 'mlflow-env')
            if denied:
                pending[name] = (airflow_replay.credentials(secret)[0], denied)
        except (ValueError, RuntimeError) as exc:
            raise RuntimeError(f'{name}: {exc}') from None
    if pending:
        raise replay_grants.MissingGrants(pending)


def ensure_airflow_access(kube, run_id, run, speed, linked):
    from infra.srcs.support.rustfs import replay_grants
    try:
        verify_airflow_access(kube, run_id, speed)
    except replay_grants.MissingGrants as missing:
        if not linked:
            raise
        # Never load management credentials during review, sync, or an ordinary replay.
        verify_link(kube, run_id, run, speed)
        idle(kube, '', run_id)
        management = ['kubectl', '-n', 'ci-cd', '--request-timeout=20s']
        manager = read_object(management, 'secret', 'rustfs-replay-grant')['data']
        replay_grants.apply_missing(run_id, retraining_end(speed), missing.pending, manager)
    else:
        return
    # Re-read both worker Secrets and probe every scheduled path. No automatic second grant.
    verify_airflow_access(kube, run_id, speed)


def submit(run_id, job, retraining_speed=None, *, delta_root=None, linked=False):
    kube = KUBE

    def read(name):
        return json.loads(subprocess.check_output(kube + ['get', 'configmap', name, '-o', 'json']))['data']

    config = run_id + '-run' if job else 'redis-consumer-run'
    run = read(config)
    if run.get('RUN_ID') != run_id:
        raise ValueError('Replay ConfigMap ID mismatch')
    if retraining_speed and run.get('DATA06_REPLAY_SPEED') != retraining_speed:
        raise ValueError('Replay ConfigMap speed mismatch')
    if job and not linked and (SPLIT in run or BACKLOG in run or read(SHARED).get('TEAM5_REPLAY_LINK')):
        raise ValueError('Linked rehearsals require --new-run')
    if linked:
        verify_link(kube, run_id, run, retraining_speed)
        idle(kube, '', run_id)
    if retraining_speed:
        ensure_airflow_access(kube, run_id, run, retraining_speed, linked)
        if linked:
            # The probe covers every scheduled model. Recheck the lock and rollout after it.
            verify_link(kube, run_id, run, retraining_speed)
            idle(kube, '', run_id)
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
    parser.add_argument('--backlog-report', type=Path,
                        help='Reviewed 15x simultaneous-batch result for a fresh rehearsal only')
    parser.add_argument('--split-training', action='store_true', help='Use #529 history only for a fresh evaluation')
    parser.add_argument('--new-run', action='store_true', help='Link a fresh November rehearsal only')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--sync-owner', help='Prepare new ConfigMaps under an approved exclusive lock, without starting')
    mode.add_argument('--output', type=Path, help='New review JSON file (default: stdout)')
    mode.add_argument('--start', action='store_true',
                      help='Start after serving review. With --new-run, add missing Airflow grants and recheck.')
    return parser.parse_args(argv)


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
    launch(parse_args(sys.argv[1:]))
