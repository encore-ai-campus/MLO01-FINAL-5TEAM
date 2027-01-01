"""Validate only rendered resources from the reviewed GitOps revision, without a cluster."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'dispatcher'))
import ci
import pinned_inputs as inputs
import check
import external_refs
import redis_transition
from check import require
from versions import validate_images


def local_inputs(path):
    # Keep the plan agent offline even when main contains a remote Kustomize base.
    require(not any(p.is_symlink() for p in path.rglob('*')), 'Redirected GitOps file')
    for entry in path.rglob('kustomization.yaml'):
        spec = check.read(entry)
        if 'patches' in spec and entry.parent == path and redis_transition.legacy_patch(entry):
            spec.pop('patches')
        require(set(spec) <= {'apiVersion', 'kind', 'resources', 'components',
                              'configMapGenerator', 'replacements'}, 'Unreviewed Kustomize field')
        files = list(spec.get('resources', []))
        for generator in spec.get('configMapGenerator', []):
            require(set(generator) <= {'name', 'options', 'literals', 'files'}, 'Unsafe generator')
            files.extend(item.split('=', 1)[-1] for item in generator.get('files', []))
        for directory in spec.get('components', []):
            files.append(directory + '/kustomization.yaml')
        for name in files:
            item = entry.parent / name
            require(re.fullmatch(r'[a-zA-Z0-9_./-]+', name) and item.resolve().is_relative_to(entry.parent)
                    and item.resolve() == item and item.is_file(), 'Non-local Kustomize input')


def live_decision(docs):
    # Remain dormant until the reviewed activation contract is installed outside GitOps.
    require(len(docs) == 1 and docs[0].get('kind') == 'Deployment'
            and docs[0].get('apiVersion') == 'apps/v1'
            and docs[0]['metadata']['name'] == 'live-decision', 'Unexpected live owner')
    spec = docs[0]['spec']
    template = spec['template']
    labels = {'app': 'live-decision'}
    require(docs[0]['metadata'].get('namespace') == 'default' and not spec.get('paused')
            and type(spec.get('replicas')) is int and spec['replicas'] in (0, 1)
            and spec['strategy'] == {'type': 'Recreate'}
            and spec['selector'] == {'matchLabels': labels}
            and template['metadata']['labels'] == labels, 'Live handoff not approved')
    pod = template['spec']
    require(len(pod['containers']) == 1 and not pod.get('initContainers') and not pod.get('volumes')
            and pod.get('automountServiceAccountToken') is False, 'Unexpected live pod')
    container = pod['containers'][0]
    require(container['name'] == 'live-decision' and not container.get('args')
            and not container.get('envFrom') and not container.get('volumeMounts')
            and container.get('command') == ['python3', '-u', '/opt/data06/live_decision.py'],
            'Invalid live entrypoint')
    validate_images('live-decision', pod, gitops=True)
    live_environment(container['env'])
    if spec['replicas'] == 1:
        import live_guard
        require(os.environ.get('CI_LIVE_ACTIVATION_SHA256') == live_guard.active_contract(docs[0]),
                'Live handoff not approved')


def live_environment(entries):
    run = 'live-web-20261214-run'
    names = {key: run for key in ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC')}
    names['DATA06_DECISION_ID_RETENTION_SECONDS'] = 'nov-full-20261212-run'
    expected = {key: dict(name=key, valueFrom=dict(configMapKeyRef=dict(name=cm, key=key)))
                for key, cm in names.items()}
    expected['KAFKA_BOOTSTRAP_SERVERS'] = dict(name='KAFKA_BOOTSTRAP_SERVERS',
        value='192.168.0.237:9092,192.168.0.238:9092,192.168.0.239:9092')
    expected['LIVE_STATE_TOPIC'] = dict(name='LIVE_STATE_TOPIC', value='live-judge-$(RUN_ID)')
    keys = [entry['name'] for entry in entries]
    require(len(keys) == len(expected) and dict(zip(keys, entries)) == expected
            and keys.index('RUN_ID') < keys.index('LIVE_STATE_TOPIC'), 'Invalid live Kafka bindings')


def stream_layout(deployments):
    """Only the Kafka-offset consumer may diverge from the parked drivers."""
    _, consumer = redis_transition.validate_consumer(deployments['redis-consumer'])
    run, = [e for e in consumer['env'] if e['name'] == 'RUN_ID']
    if run['valueFrom']['configMapKeyRef']['name'] == external_refs.RUN_MAPS[0]:
        for name in ('spark-decision', 'delta-loader'):
            spec = deployments[name]['spec']
            replicas = spec.get('replicas')
            require(type(replicas) is int and replicas == 0 and not spec.get('paused'),
                    'Separate Redis replay requires a stopped ' + name)


def selected_sources(plan, available):
    """Render only the source contracts used by this CI plan, never an arbitrary path."""
    from detect_changes import load_rules
    jobs = load_rules()['pipelines']
    requested = set(plan['ci']['validate_manifests'])
    images = plan['cd_candidates']['images']
    for job in set(plan['ci']['checks']) | plan['ci']['builds'].keys():
        if job in jobs:
            spec = jobs[job]
            requested.update(images.get(spec['image'], spec['targets']))
    if plan.get('dags') or 'airflow-worker-release' in requested:
        requested.add('airflow')
    if requested & {'backend', 'airflow'}:
        requested.update(('backend', 'airflow'))
    if 'spark' in requested:
        requested.add('spark-nov-full')
    if 'redis-consumer' in requested:
        requested.update(('delta', 'spark-nov-full'))
    # Keep the complete paired contracts for inputs the build actually consumes.
    required = {'frontend', 'airflow-task-release'} & requested
    if {'backend', 'ml'} & plan['ci']['builds'].keys():
        required.update(('backend', 'airflow'))
    require(required <= available.keys(), 'Missing GitOps build input')
    return {k: v for k, v in available.items() if k in requested and k in ci.APPLICATIONS}


def live_redis_registration(docs):
    # Registration does not add this independent consumer to image promotion.
    doc, = docs
    spec = doc['spec']
    name = 'live-redis-consumer'
    labels = {'app': name}
    require(doc['kind'] == 'Deployment' and doc['metadata']['name'] == name
            and doc['apiVersion'] == 'apps/v1' and spec['strategy'] == {'type': 'Recreate'}
            and type(spec['replicas']) is int and spec['replicas'] == 1
            and spec['selector'] == {'matchLabels': labels}
            and spec['template']['metadata']['labels']['app'] == name, 'Unexpected live Redis owner')
    pod = spec['template']['spec']
    worker, = pod['containers']
    init, = pod['initContainers']
    require(init['name'] == 'provide-prometheus-client' and worker['name'] == 'redis-consumer'
            and worker['command'] == ['python3', '-u', '/opt/data06/stream.py'], 'Unexpected live Redis worker')
    validate_images('redis-consumer', pod, gitops=True)
    live_redis_inputs(worker)


def live_redis_inputs(worker):
    env = {item['name']: item for item in worker['env']}
    require(len(env) == len(worker['env']) and 'DATA06_REDIS_GROUP_ID' not in env,
            'Conflicting live Redis environment')
    for key in ('RUN_ID', 'ACTION_TOPIC', 'REFINED_TOPIC', 'DATA06_REPLAY_SPEED', 'DATA06_STARTING_OFFSETS_JSON'):
        ref = {'configMapKeyRef': {'name': 'live-web-20261214-run', 'key': key}}
        require(env.get(key) == {'name': key, 'valueFrom': ref}, 'Unexpected live Redis source: ' + key)
    args = worker['args']
    flags = [arg for arg in args if arg.startswith('--')]
    require(len(flags) == len(set(flags)) and '--redis-recovery' not in flags
            and {'--continuous', '--redis-direct', '--live-action-clock'} <= set(flags),
            'Unexpected live Redis mode')
    for flag, value in (('--stage', 'redis'), ('--redis-direct-offsets', 'kafka'), ('--run-id', '$(RUN_ID)'),
                        ('--topic', '$(ACTION_TOPIC)'), ('--refined-topic', '$(REFINED_TOPIC)')):
        require(flag in args and args[args.index(flag) + 1:args.index(flag) + 2] == [value],
                'Unexpected live Redis argument: ' + flag)


def render_application(path, app):
    local_inputs(path)
    raw = subprocess.run(['kubectl', 'kustomize', str(path)], capture_output=True, check=True, timeout=45).stdout
    docs = list(yaml.safe_load_all(raw))
    require(docs, 'Empty app ' + app)
    if app == 'live-decision':
        live_decision(docs)
    if app == 'live-redis-consumer':
        live_redis_registration(docs)
    return docs


def record_deployment(deployments, app, name, obj):
    if name in {'live-decision', 'live-redis-consumer'}:
        require(app == name, 'Unexpected live owner')
    # The registration-only consumer already passed its independent input checks.
    if name != 'live-redis-consumer':
        deployments[name] = obj


def inventory(root, selected=None):
    apps = ci.validate_cutover(root) if selected is None else selected
    rules = check.read(root / 'migration/ownership/sources.yaml')
    external = {n for names in rules['externalConfigMaps'].values() for n in names}
    owners = {n: app for app, names in rules['configMaps'].items() for n in names}
    require(len(owners) == sum(map(len, rules['configMaps'].values())) and not external & owners.keys(),
            'Conflicting ConfigMap ownership')
    if selected is None:
        require({p.relative_to(root).as_posix() for p in (root/'apps').iterdir() if p.is_dir()} == set(apps.values()),
                'Unregistered GitOps directory')
    seen, rendered, maps, deployments, actual = set(), {}, {}, {}, {}
    for app, directory in apps.items():
        docs = render_application(root / directory, app)
        rendered[app] = docs
        for obj in docs:
            meta, kind = obj['metadata'], obj['kind']
            name = meta['name']
            require(meta.get('namespace', 'default') == 'default' and (kind, name) not in seen
                    and kind not in ('Secret', 'List', 'Pod', 'Job', 'CronJob', 'SecretList'),
                    'Unexpected or duplicate resource in ' + app)
            seen.add((kind, name))
            if kind == 'Deployment':
                record_deployment(deployments, app, name, obj)
            if kind == 'ConfigMap':
                key = name if name in owners else re.sub(r'-[a-z0-9]{10}$', '', name)
                require(owners.get(key) == app and key not in maps, 'Unexpected ConfigMap in ' + app)
                actual[key] = name
                maps[key] = obj.get('data', {})
    require({k for k, app in owners.items() if app in apps} == maps.keys(), 'Unresolved ConfigMaps')
    # Same reference and Secret key contract as CD, without querying external objects.
    external_refs.requirements(rendered, rules, scoped=selected is not None)
    if 'redis-consumer' in apps:
        stream_layout(deployments)
    pods = {name: doc['spec']['template']['spec'] for name, doc in deployments.items()}
    if 'redis-consumer' in apps:
        require(pods['redis-consumer']['containers'][0]['image'] == pods['redis-recovery-watcher']['containers'][0]['image'],
                'Redis consumer and recovery watcher images differ')
    return pods, maps, actual, external


class BindingSources(NamedTuple):
    policy: dict
    maps: dict
    actual: dict
    external: set


def bindings(name, rule, pod, sources, brokers):
    policy, maps, actual, external = sources
    container, = [c for c in pod['containers'] if c['name'] == rule['container']]
    env = {e['name']: e for e in container.get('env', [])}
    config = rule.setdefault('config', {})
    if name in policy['web']:
        runtime = name + '-runtime'
        require(not any('configMapRef' in e for e in container.get('envFrom', [])), 'Unexpected web source')
        rule['configFrom'] = []
        for key in maps[runtime]:
            entry = env.get(key, {})
            ref = entry.get('valueFrom', {}).get('configMapKeyRef', {})
            require(ref.get('name') == actual[runtime] and ref.get('key') == key and 'value' not in entry
                    and (not ref.get('optional') or key == 'REC_FALLBACK_LIVE_RUN_ID'), 'Invalid web binding ' + key)
            ref['name'] = runtime
        check.public_values(maps[runtime], runtime)
    if name in policy['directPipeline']:
        for key in config.pop('pipeline-config'):
            value = env.get(key, {}).get('value')
            require(isinstance(value, str) and value.strip() and 'valueFrom' not in env[key],
                    'Missing pipeline input ' + key)
            check.public_values({key: value}, name)
            if key.endswith('_STORAGE_FORMAT'):
                require(value == 'compressed', 'Invalid storage format')
            if key == 'KAFKA_BOOTSTRAP_SERVERS':
                brokers.add(value)
    if name in policy['streams']:
        run = env['RUN_ID']['valueFrom']['configMapKeyRef']['name']
        consumer_run, driver_run = external_refs.RUN_MAPS
        require(run in external and (run == driver_run or (name == 'redis-consumer' and run == consumer_run)),
                'Unexpected replay settings for ' + name)
        config[run] = config.pop(check.RUN_MAP)


OWNER = {'event-replay': 'replay', 'spark-decision': 'spark-nov-full',
         'delta-loader': 'delta', 'airflow-task-template': 'airflow'}


def airflow_inputs(root, pods, maps, policy):
    release = maps['airflow-worker-release']
    api, = [c for c in pods['backend']['containers'] if c['name'] == 'fastapi']
    require(ci.model_pair({'ml': 'candidate'}, apps=root/'apps')['backend'] == api['image']
            and ci.model_pair({'backend': 'candidate'}, apps=root/'apps')['ml'] == release['image'],
            'Rendered API or training image differs from compatibility inputs')
    sha = release['gitCommit']
    require(re.fullmatch('[a-f0-9]{40}', sha) and maps['airflow-config']['ML_TRAINING_GIT_COMMIT'] == sha
            and re.fullmatch(re.escape(ci.REPO + ':ml-train-sha-' + sha) + r'@sha256:[a-f0-9]{64}', release['image'])
            and maps['airflow-control-config']['AIRFLOW__CORE__EXECUTOR'] == 'KubernetesExecutor',
            'Invalid Airflow worker binding')
    check.check_worker_bindings(check.read(root/'apps/airflow/components/airflow-ml/kustomization.yaml'))
    worker = yaml.safe_load(maps[policy['executor']]['pod_template_file.yaml'])
    require(worker['kind'] == 'Pod' and worker['metadata']['name'] == 'airflow-task-template'
            and worker['spec']['containers'][0]['image'] == release['image'], 'Unbound ML image')
    pods['airflow-task-template'] = worker['spec']


def job_templates(pods, maps, policy, selected_jobs):
    for name, cm in policy['jobs'].items():
        if name not in selected_jobs:
            continue
        job = yaml.safe_load(maps[cm]['job.yaml'])
        require(job['kind'] == 'Job' and job['metadata'].get('name', job['metadata'].get('generateName', '').rstrip('-')) == name
                and job['spec']['backoffLimit'] == 0,
                'Invalid next Job')
        pod = job['spec']['template']['spec']
        require(pod['restartPolicy'] == 'Never' and all(c['image'] == maps[cm]['image']
                for c in pod.get('initContainers', []) + pod['containers']), 'Job release mismatch')
        pods[name] = pod


def daily_input(root, policy, maps):
    daily = inputs.daily((root/'apps'/policy['task']/inputs.DAILY).read_text(encoding='utf8'))
    task = maps[policy['task']]
    require(re.fullmatch(re.escape(ci.REPO) + r':airflow-task-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}', task['image'])
            and yaml.safe_load(daily.replace('__TASK_IMAGE__', task['image'])) == yaml.safe_load(task['daily-task.yaml']),
            'Daily projection mismatch')
    return daily.encode()


def pod_contracts(root, apps, pods, sources, contract):
    policy, maps, _, _ = sources
    brokers = set()
    for group in contract['groups'].values():
        for name, rule in group.items():
            if OWNER.get(name, name) not in apps:
                continue
            pod = deepcopy(pods.pop(name))
            bindings(name, rule, pod, sources, brokers)
            check.check_pod(name, rule, pod, maps, contract['secrets'], gitops=True)
            if name != 'airflow-task-template':
                validate_images(name, pod, gitops=True)
            if name in policy['web']:
                check.check_app(name, maps[name + '-runtime'], pod, root=root/'apps')
    require(len(brokers) <= 1, 'Inconsistent stream inputs')
    if 'cloudflared' in apps:
        validate_images('cloudflared', pods.pop('cloudflared'))
    if 'redis-consumer' in apps:
        validate_images('redis-consumer', pods.pop('redis-recovery-watcher'))
    pods.pop('live-decision', None)
    require(not pods, 'Unrecognized Deployment')


def validate(root, plan=None):
    if plan is None:
        import preflight
        preflight.controls(ci.ROOT)
        selected = None
        apps = ci.APPLICATIONS
    else:
        selected = selected_sources(plan, ci.build_sources(root))
        apps = set(selected)
    pods, maps, actual, external = inventory(root, selected)
    contract = check.read(HERE / 'contracts.yaml')
    policy = contract['gitops']
    if 'airflow' in apps:
        require('airflow-training' in external, 'Missing external Airflow training contract')
        maps['airflow-training'] = {}
        airflow_inputs(root, pods, maps, policy)
    job_templates(pods, maps, policy, {name for name in policy['jobs'] if OWNER.get(name, name) in apps})
    pod_contracts(root, apps, pods, BindingSources(policy, maps, actual, external), contract)
    files = {}
    if policy['task'] in apps:
        files[inputs.DAILY] = daily_input(root, policy, maps)
    if 'frontend' in apps:
        files[inputs.NGINX] = maps['frontend-nginx']['default.conf'].encode()
    return files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('--plan', type=Path)
    args = parser.parse_args()
    if args.plan:
        plan = json.loads(args.plan.read_bytes())
        revision = plan['gitops_revision']
        require(ci.checkout_revision(args.root) == revision, 'GitOps checkout changed')
    files = validate(args.root.resolve(), plan if args.plan else None)
    if args.plan:
        require(ci.checkout_revision(args.root) == revision, 'GitOps changed during checks')
        folder = args.plan.parent
        plan['inputs'] = inputs.freeze(folder/'inputs', files, revision)
        if inputs.NGINX in files:
            (folder/'nginx.sha256').write_text(plan['inputs']['hashes'][inputs.NGINX], encoding='ascii')
        args.plan.write_text(json.dumps(plan, indent=2) + '\n', encoding='utf8')
    print('GitOps rendered contracts OK. External values require CD checks.')


if __name__ == '__main__':
    try:
        main()
    except (yaml.YAMLError, KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit('GitOps inputs rejected: ' + (str(exc) if isinstance(exc, check.ConfigError) else type(exc).__name__))
