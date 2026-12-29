"""Submit existing day-close Jobs for replay boundaries with verified completion files."""

import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import time

import yaml

from boundary_coverage import MODE, verify_sparse_coverage


ANNOTATION = 'day-close.team5.io/'
READ_BOUNDARIES = '''
import json, os, sys
import redis
with redis.Redis.from_url(os.environ['DATA06_REDIS_URL'], db=0, decode_responses=True,
                          socket_connect_timeout=5, socket_timeout=5) as client:
    if client.connection_pool.connection_kwargs.get('db') != 0:
        raise SystemExit('Replay boundaries require Redis DB 0')
    print(json.dumps(client.hgetall('rec:replay:boundaries:' + sys.argv[1])))
'''
READ_STATE = '''
from pathlib import Path
import json, sys
root = Path('/state').resolve()
files = [Path(x).resolve() for x in sys.argv[1:]]
if not all(p.is_relative_to(root) for p in files):
    raise SystemExit('Receipt path outside the shared volume')
try:
    result = [json.loads(p.read_text(encoding='utf-8')) for p in files]
except FileNotFoundError:
    result = None
print(json.dumps(result))
'''
VERIFY_COMPLETION = '''
import hashlib, json, sys
with open(sys.argv[1], encoding='utf-8') as source:
    canonical = json.dumps(json.load(source), sort_keys=True, separators=(',', ':'))
if hashlib.sha256(canonical.encode()).hexdigest() != sys.argv[2]:
    raise SystemExit('The completion document changed after Job submission')
'''


def utc(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
        raise ValueError('Expected a UTC timestamp')
    return stamp.astimezone(timezone.utc)


def offsets(value):
    if not isinstance(value, dict) or not value or not all(
        isinstance(key, str) and re.fullmatch(r'0|[1-9][0-9]*', key)
        and type(pos) is int and pos >= 0 for key, pos in value.items()
    ):
        raise ValueError('Invalid partition positions')
    return value


def is_full_final(record, cutoff, previous):
    """Fail closed for partial runs, missing evidence and regressing partitions."""
    if (record.get('input_end_reason') != 'source_exhausted' or previous is None
            or previous[0] != cutoff - timedelta(days=1)
            or cutoff != cutoff.replace(hour=0, minute=0, second=0, microsecond=0)):
        return False
    try:
        last = utc(record['last_emitted_event_time_utc'])
        end = utc(record['configured_end_utc'])
        positions = offsets(record['behavior_end_offsets'])
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    # This replay has second-resolution events. Do not infer a full final day
    # from a rounded midnight timestamp alone.
    return (end == cutoff and cutoff - timedelta(seconds=1) <= last < cutoff
            and positions.keys() == previous[1].keys()
            and all(pos >= previous[1][key] for key, pos in positions.items())
            and positions != previous[1])


def boundaries(records, run_id, topic):
    """Read continuous replay cutoffs. An incomplete final cutoff never starts a Job."""
    previous = None
    fields = sorted(records, key=utc)
    for field in fields:
        record = json.loads(records[field])
        cutoff = utc(field)
        if record['record_kind'] == 'final':
            if field != fields[-1] or not is_full_final(record, cutoff, previous):
                continue
        elif record['record_kind'] != 'day_boundary':
            continue
        if (record.get('schema_version') != 1 or record['replay_run_id'] != run_id
                or record['behavior_topic'] != topic or utc(record['boundary_time_utc']) != cutoff
                or record['offset_semantics'] != 'next_offset_exclusive'
                or cutoff != cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
                or not re.fullmatch(r'[a-f0-9]{64}', record['boundary_id'])):
            raise ValueError('Replay boundary identity or format mismatch')
        previous = cutoff, offsets(record['behavior_end_offsets'])
        yield cutoff, record


def validate_receipts(record, receipt, completion):
    """Match processing evidence to the exact original boundary and Silver version."""
    run_id, topic = record['replay_run_id'], record['behavior_topic']
    cutoff, end = utc(record['boundary_time_utc']), record['behavior_end_offsets']
    if (receipt['run_id'] != run_id or receipt['action_topic'] != topic
            or utc(receipt['boundary_time_utc']) != cutoff or offsets(receipt['end_offsets']) != end
            or receipt.get('boundary_id') != record['boundary_id']):
        raise ValueError('Processing receipt belongs to a different replay boundary')
    for stage in ('decision', 'redis', 'delta'):
        progress = offsets(receipt['completed_offsets'][stage])
        if set(progress) != set(end) or any(progress[p] < end[p] for p in end):
            return False
    version = receipt['delta_version']
    if (type(version) is not int or version < 0 or completion['replay_run_id'] != run_id
            or utc(completion['complete_before_utc']) != cutoff
            or completion.get('all_stages_drained') is not True
            or completion.get('coverage_checked') is not True
            or completion['delta_versions']['silver_behavior'] != version):
        raise ValueError('Invalid Delta version or completion document')
    ranges = completion['source_end_offsets']
    if set(ranges) != set(end):
        raise ValueError('Completion partitions differ from the replay boundary')
    for partition, high in end.items():
        low, observed_high = ranges[partition]
        if type(low) is not int or type(observed_high) is not int or not 0 <= low <= observed_high == high:
            raise ValueError('Completion range differs from the replay boundary')
    if completion.get('coverage_mode') == MODE:
        verify_sparse_coverage(completion, ranges)
        return True
    if 'coverage_mode' in completion:
        raise ValueError('Unknown completion coverage mode')
    for name in ('raw_coverage', 'clean_coverage'):
        observed = completion[name]
        by_partition = {str(row['partition']): row for row in observed}
        if len(by_partition) != len(observed) or set(by_partition) - set(end):
            raise ValueError('Invalid completion coverage partitions')
        for partition, (low, high) in ranges.items():
            row = by_partition.get(partition, {})
            size = high - low
            if (row.get('rows', 0) != size or row.get('distinct_offsets', 0) != size
                    or size and (row.get('minimum'), row.get('maximum')) != (low, high - 1)):
                raise ValueError('Delta coverage is incomplete or duplicated')
    return True


def kube(namespace, *args, stdin=None):
    command = ['kubectl', '--request-timeout=25s', '-n', namespace, *args]
    result = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=35)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'kubectl returned an error')
    return result.stdout


def pod_json(args, target, container, script, *values):
    return json.loads(kube(args.namespace, 'exec', target, '-c', container, '--',
                           'python3', '-B', '-c', script, *values))


def release_input(args, name, attempt):
    """Resolve only the next Job. Existing days and retries retain their image."""
    previous = name if attempt == 1 else name.replace(f'-a{attempt}-auto', f'-a{attempt-1}-auto')
    raw = kube(args.namespace, 'get', 'job', previous, '--ignore-not-found', '-o', 'json')
    if raw.strip():
        old = json.loads(raw)['spec']['template']['spec']
        images = {c['image'] for c in old['initContainers'] + old['containers']}
        image, = images
    else:
        if attempt > 1:
            raise ValueError('Missing previous day-close attempt')
        data = json.loads(kube(args.namespace, 'get', 'configmap', 'day-close-template', '-o', 'json'))['data']
        manifest = yaml.safe_load(data['job.yaml'])
        image = data['image']
        pod = manifest['spec']['template']['spec']
        stages = pod['initContainers'] + pod['containers']
        if (manifest['kind'] != 'Job' or [c['name'] for c in stages] != ['quality', 'rank', 'publish']
                or any(c['image'] != image for c in stages)):
            raise ValueError('Invalid day-close release')
    if not re.fullmatch(r'seonghyeonjo2/final-project:daily-batch-(?:sha-[0-9a-f]{7}|v[0-9]+)@sha256:[0-9a-f]{64}', image):
        raise ValueError('Unpinned day-close image')
    # Keep the control-plane approved service account, commands, mounts and secrets.
    # The release ConfigMap supplies only the image for the three approved stages.
    approved = yaml.safe_load(args.template.read_text(encoding='utf-8'))
    spec = approved['spec']['template']['spec']
    if [c['name'] for c in spec['initContainers'] + spec['containers']] != ['quality', 'rank', 'publish']:
        raise ValueError('Unexpected local day-close template')
    # Old SHA jobs can still use the code overlay. Never change modes on retry.
    stages = spec['initContainers'] + spec['containers']
    if raw.strip():
        legacy = [v for v in old.get('volumes', []) if v['name'] == 'batch-code']
        if legacy:
            expected, = [v for v in spec['volumes'] if v['name'] == 'batch-code']
            if legacy[0]['configMap']['name'] != expected['configMap']['name']:
                raise ValueError('Previous day-close code ConfigMap differs')
        # Compare the overlay only. Kubernetes may default other volume fields.
        def code_paths(stage):
            return sorted((m['mountPath'], m.get('subPath'), m.get('readOnly', False))
                          for m in stage.get('volumeMounts', []) if m['name'] == 'batch-code')
        expected_paths = code_paths(stages[0]) if legacy else []
        if any(code_paths(c) != expected_paths for c in old['initContainers'] + old['containers']):
            raise ValueError('Inconsistent previous day-close code mounts')
        bundled = not legacy
    else:
        bundled = ':daily-batch-sha-' in image
    if bundled:
        spec['volumes'] = [v for v in spec['volumes'] if v['name'] != 'batch-code']
        for stage in stages:
            mounts = [m for m in stage.get('volumeMounts', []) if m['name'] != 'batch-code']
            if any(m['mountPath'] == '/opt' or m['mountPath'].startswith('/opt/') for m in mounts):
                raise ValueError('Unexpected day-close code overlay')
            stage['volumeMounts'] = mounts
    return approved, image


def day_job(args, cutoff, record, receipt, completion, completion_path):
    date = (cutoff - timedelta(days=1)).date().isoformat()
    run_tag = hashlib.sha256(args.run_id.encode()).hexdigest()[:12]
    mode = 'auto' if getattr(args, 'automatic', False) else 'fallback' if args.publish_fallback else 'stage'
    attempt = args.attempt if args.retry_day == date else 1
    name = f'day-close-{run_tag}-{date}-a{attempt}-{mode}'
    if getattr(args, 'release_template', False):
        from copy import copy
        args = copy(args)
        manifest, args.image = release_input(args, name, attempt)
    else:
        manifest = yaml.safe_load(args.template.read_text(encoding='utf-8'))
    top = manifest['metadata']
    top.pop('generateName', None)
    top['name'] = name
    top['labels'] = {'app': 'day-close', 'day-close.team5.io/run': run_tag}
    identity = {
        'run-id': args.run_id, 'utc-day': date, 'completion-file': str(completion_path),
        'october-parquet': args.october_parquet, 'attempt': str(attempt), 'revision': '1',
        'boundary-id': record['boundary_id'],
    }
    if mode == 'auto':
        identity['processing-config'] = hashlib.sha256(json.dumps(
            [args.kafka, args.refined_topic, args.redis_group, args.bronze_root,
             args.silver_root, args.start_offsets, args.image, args.wait_seconds],
            sort_keys=True).encode()).hexdigest()
    else:
        identity.update({'delta-version': str(receipt['delta_version']),
                         'completion-sha256': hashlib.sha256(json.dumps(
                             completion, sort_keys=True, separators=(',', ':')).encode()).hexdigest()})
    top['annotations'] = {ANNOTATION + key: value for key, value in identity.items()}
    pod = manifest['spec']['template']
    pod['metadata']['annotations'].update(top['annotations'])
    for container in pod['spec']['initContainers'] + pod['spec']['containers']:
        for var in container.get('env', []):
            if var['name'] == 'DATA06_SILVER_DELTA_URI':
                var.clear()
                var.update(name='DATA06_SILVER_DELTA_URI', value=args.silver_root)
        if args.image:
            container['image'] = args.image
    image = pod['spec']['initContainers'][0]['image']
    if mode == 'auto':
        manifest['spec']['backoffLimit'] = 2
        qualify = deepcopy(pod['spec']['initContainers'][0])
        qualify['name'] = 'wait-for-processing'
        qualify['args'] = ['python3', '/opt/data09/boundary_evidence.py',
                           json.dumps(record, sort_keys=True), str(completion_path)]
        # Earlier SHA images lack the six-file manifest. Fail before any batch writes.
        if getattr(args, 'release_template', False) and not any(
                v['name'] == 'batch-code' for v in pod['spec']['volumes']):
            qualify['args'] = ['sh', '-ec', 'sha256sum -c /opt/data09/day-close.sha256 && exec "$@"',
                               'verify-day-close', *qualify['args']]
        qualify['env'] += [{'name': key, 'value': value} for key, value in {
            'BOUNDARY_KAFKA': args.kafka, 'BOUNDARY_REFINED_TOPIC': args.refined_topic,
            'BOUNDARY_REDIS_GROUP': args.redis_group, 'BOUNDARY_BRONZE_ROOT': args.bronze_root,
            'BOUNDARY_START_OFFSETS': json.dumps(args.start_offsets, sort_keys=True),
            'BOUNDARY_WAIT_SECONDS': str(args.wait_seconds)}.items()]
        for init in pod['spec']['initContainers']:
            init['env'] = [*init['env'], {'name': 'BOUNDARY_ID', 'value': record['boundary_id']}]
        interest = deepcopy(pod['spec']['initContainers'][-1])
        interest['name'] = 'interest'
        interest['args'] = ['python3', '/opt/data09/boundary_publish.py', 'interest']
        pod['spec']['initContainers'] = [qualify, *pod['spec']['initContainers'], interest]
        publish = pod['spec']['containers'][0]
        publish['env'] = [*publish['env'], {'name': 'BOUNDARY_ID', 'value': record['boundary_id']}]
        publish['args'] = ['python3', '/opt/data09/boundary_publish.py', 'publish']
        if getattr(args, 'online', False):
            identity['online-redis-secret'] = args.online_redis_secret
            identity['interest-definition-version'] = args.interest_definition_version
            if getattr(args, 'spark_publisher', False):
                identity['publisher-credential'] = 'spark-jceks'
            top['annotations'].update({ANNOTATION + key: value for key, value in identity.items()})
            pod['metadata']['annotations'].update(top['annotations'])
            publish['env'] += [
                {'name': 'BOUNDARY_REDIS_URL', 'valueFrom': {'secretKeyRef': {
                    'name': args.online_redis_secret, 'key': 'REDIS_URL'}}},
                {'name': 'BOUNDARY_INTEREST_VERSION', 'value': args.interest_definition_version},
            ]
            publish['resources'] = deepcopy(interest['resources'])
            publish['volumeMounts'] = deepcopy(interest['volumeMounts'])
            if getattr(args, 'spark_publisher', False):
                publish.pop('envFrom', None)
                publish['env'].append({'name': 'BOUNDARY_SPARK_PUBLISHER', 'value': '1'})
        return manifest
    pod['spec']['initContainers'].insert(0, {
        'name': 'verify-completion', 'image': image,
        'command': ['python3', '-B', '-c', VERIFY_COMPLETION, str(completion_path),
                    identity['completion-sha256']],
        'volumeMounts': [{'name': 'state', 'mountPath': '/state', 'readOnly': True}],
        'resources': {'requests': {'cpu': '25m', 'memory': '32Mi'}, 'limits': {'memory': '128Mi'}},
    })
    if not args.publish_fallback:
        publish = pod['spec']['containers'][0]
        publish.clear()
        publish.update(name='verify-staged', image=image,
                       command=['python3', '-B', '-c',
                                'print("Quality and ranking finished. Staged output retained.")'],
                       resources={'requests': {'cpu': '25m', 'memory': '32Mi'},
                                  'limits': {'memory': '128Mi'}})
    return manifest


def final_submitted(args, manifest, date, record):
    # Retry attempts can have different Job names for one publication.
    run_label = manifest['metadata']['labels'][ANNOTATION + 'run']
    jobs = json.loads(kube(args.namespace, 'get', 'jobs', '-l',
                           f'{ANNOTATION}run={run_label}', '-o', 'json'))
    if jobs.get('metadata', {}).get('continue'):
        raise ValueError('Incomplete final Job list')
    submitted = False
    for other in jobs['items']:
        ann = other['metadata'].get('annotations', {})
        if ann.get(ANNOTATION + 'run-id') != args.run_id or ann.get(ANNOTATION + 'utc-day') != date:
            continue
        if ann.get(ANNOTATION + 'boundary-id') != record['boundary_id']:
            raise ValueError(f'Conflicting final boundary for {date}')
        if not any(c['type'] == 'Failed' and c['status'] == 'True'
                   for c in other.get('status', {}).get('conditions', [])):
            submitted = True
    return submitted


def existing_states(raw, manifest, name):
    job = json.loads(raw)
    wanted = manifest['metadata']['annotations']
    if any(job['metadata'].get('annotations', {}).get(k) != v for k, v in wanted.items()):
        raise ValueError(f'Job {name} exists with different inputs')
    states = {c['type'] for c in job.get('status', {}).get('conditions', []) if c['status'] == 'True'}
    if 'Failed' in states:
        raise RuntimeError(f'{name} failed. Inspect the Job and retry this snapshot with a new attempt.')
    return states


def launch_dependencies(args):
    """Recheck the selected execution immediately before creating a release Job."""
    def get(kind, name, output):
        return kube(args.namespace, 'get', kind, name, '-o', output).strip()

    if get('pvc', 'delta-state', 'jsonpath={.status.phase}') != 'Bound':
        raise ValueError('Missing bound delta-state')
    keys = ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'DATA06_REPLAY_SPEED')
    sources = ('redis-consumer-run', 'nov-full-20261212-run')
    maps = [json.loads(get('configmap', name, 'json'))['data'] for name in sources]
    expected = (args.run_id, args.action_topic, args.refined_topic)
    if (any(tuple(data[k] for k in keys[:3]) != expected for data in maps)
            or maps[0][keys[3]] != maps[1][keys[3]] or not 0 < float(maps[0][keys[3]]) < 18
            or get('configmap', 'airflow-training', 'jsonpath={.data.REPLAY_RUN_ID}') != args.run_id):
        raise ValueError('Inconsistent day-close run settings')
    required = {'team5-dockerhub': {'.dockerconfigjson'}, 'delta-rustfs-credentials': {'rustfs-spark.jceks'}}
    if not args.spark_publisher:
        required['fallback-publisher'] = {'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'}
    if args.online:
        required.setdefault(args.online_redis_secret, set()).add('REDIS_URL')
    for name, names in required.items():
        fields = get('secret', name, 'go-template={{range $k,$v := .data}}{{println $k}}{{end}}')
        if not names <= set(fields.splitlines()):
            raise ValueError('Missing day-close Secret keys')


def reconcile(args):
    records = pod_json(args, args.redis_pod, args.redis_container, READ_BOUNDARIES, args.run_id)
    for cutoff, record in boundaries(records, args.run_id, args.action_topic):
        date = (cutoff - timedelta(days=1)).date().isoformat()
        directory = args.receipt_root / args.run_id / date
        completion_path = directory / 'processing-complete.json'
        receipt = completion = None
        if getattr(args, 'automatic', False):
            completion_path = directory / ('processing-' + record['boundary_id'] + '.json')
        else:
            evidence = pod_json(args, args.state_pod, args.state_container, READ_STATE,
                                str(directory / 'boundary-receipt.json'), str(completion_path))
            if evidence is None or not validate_receipts(record, *evidence):
                print(json.dumps({'event': 'waiting_for_processing', 'run_id': args.run_id,
                                  'day': date}), flush=True)
                break
            receipt, completion = evidence
            if completion.get('coverage_mode') == MODE and not args.image:
                raise ValueError('The read_committed completion format requires a rebuilt --image')
            if receipt['delta_uri'] != f'{args.silver_root}/{args.run_id}/silver_behavior':
                raise ValueError('Receipt points outside the configured Silver table')
        manifest = day_job(args, cutoff, record, receipt, completion, completion_path)
        name = manifest['metadata']['name']
        raw = kube(args.namespace, 'get', 'job', name, '--ignore-not-found', '-o', 'json')
        if raw.strip():
            states = existing_states(raw, manifest, name)
            if 'Complete' in states:
                continue
            break
        if args.automatic and record['record_kind'] == 'final' and final_submitted(args, manifest, date, record):
            return
        if getattr(args, 'release_template', False):
            launch_dependencies(args)
        action = ['create', '-f', '-']
        if not args.submit:
            action.append('--dry-run=server')
        result = kube(args.namespace, *action, stdin=json.dumps(manifest)).strip()
        print(json.dumps({'event': 'submitted' if args.submit else 'preview', 'run_id': args.run_id,
                          'day': date, 'delta_version': receipt['delta_version'] if receipt else None,
                          'job': name, 'result': result}, ensure_ascii=False), flush=True)
        if args.submit:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--action-topic', required=True)
    parser.add_argument('--october-parquet', required=True)
    parser.add_argument('--silver-root', required=True)
    parser.add_argument('--namespace', default='default')
    parser.add_argument('--receipt-root', default='/state/day-close-input', type=PurePosixPath)
    parser.add_argument('--template', default=Path(__file__).with_name('job.yaml'), type=Path)
    parser.add_argument('--redis-pod', default='deployment/redis-consumer')
    parser.add_argument('--redis-container', default='redis-consumer')
    parser.add_argument('--state-pod', default='deployment/delta-loader')
    parser.add_argument('--state-container', default='driver')
    parser.add_argument('--image')
    parser.add_argument('--release-template', action='store_true')
    parser.add_argument('--automatic', action='store_true')
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--spark-publisher', action='store_true')
    parser.add_argument('--online-redis-secret')
    parser.add_argument('--interest-definition-version', default='1')
    parser.add_argument('--kafka')
    parser.add_argument('--refined-topic')
    parser.add_argument('--redis-group')
    parser.add_argument('--bronze-root')
    parser.add_argument('--start-offsets', type=json.loads)
    parser.add_argument('--wait-seconds', type=int, default=1800)
    parser.add_argument('--attempt', default=1, type=int)
    parser.add_argument('--retry-day', type=lambda value: datetime.strptime(value, '%Y-%m-%d').date().isoformat())
    parser.add_argument('--poll-seconds', type=int, default=15)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--submit', action='store_true')
    parser.add_argument('--publish-fallback', action='store_true',
                        help='Enable existing fallback-only publisher after explicit approval')
    args = parser.parse_args()
    if args.release_template and (not args.automatic or args.namespace != 'default'):
        parser.error('Release templates are for default automatic day-close jobs')
    args.silver_root = args.silver_root.rstrip('/')
    if (not re.fullmatch(r'[a-z0-9-]{1,63}', args.run_id)
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,249}', args.action_topic)
            or not args.silver_root.startswith('s3a://')
            or not args.receipt_root.is_relative_to('/state') or '..' in args.receipt_root.parts
            or not 1 <= args.attempt <= 9999 or args.poll_seconds < 1
            or bool(args.retry_day) != (args.attempt > 1)):
        parser.error('Invalid run, source topic, shared receipt path, or retry parameters')
    if args.automatic and (not all((args.kafka, args.refined_topic, args.redis_group,
                                  args.bronze_root, args.start_offsets, args.image or args.release_template))
                           or args.publish_fallback or args.wait_seconds < 1
                           or not args.bronze_root.startswith('s3a://')
                           or args.action_topic == args.refined_topic):
        parser.error('Automatic mode needs an image, Kafka topics, Redis group, Bronze root and start offsets')
    if args.online and (not args.automatic or not args.online_redis_secret
                        or not args.interest_definition_version.isdecimal()):
        parser.error('Online publication requires automatic mode, a Redis Secret and a numeric interest version')
    if args.spark_publisher and not args.online:
        parser.error('The Spark publisher credential requires online mode')
    while True:
        reconcile(args)
        if not args.watch:
            return
        time.sleep(args.poll_seconds)


if __name__ == '__main__':
    main()
