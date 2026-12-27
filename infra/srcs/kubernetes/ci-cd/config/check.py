"""Validate repository inputs without kubectl, a cluster token or Secret contents."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import NamedTuple

import yaml

from versions import validate_images


HERE = Path(__file__).resolve().parent
K8S = HERE.parents[1]
sys.path.insert(0, str(K8S.parents[2] / 'data-pipeline/data06'))
sys.path.insert(0, str(HERE.parent / 'argocd'))
import airflow_policy
import web_policy
from replay_policy import DEFAULT_RETENTION_SECONDS, validate_replay_speed

RUN_MAP = 'redis-consumer-run'
OFFSET = 'DATA06_STARTING_OFFSETS_JSON'
RETENTION = 'DATA06_DECISION_ID_RETENTION_SECONDS'
SENSITIVE = re.compile(r'(^|_)(PASSWORD|SECRET|TOKEN|DSN|ACCESS_KEY_ID|REDIS_URL|WEBHOOK_URL|SECRET_KEY|DATABASE_URL|API_KEY|PRIVATE_KEY)$')
GROUPS = ('frontend', 'backend', 'pipeline', 'airflow')


class ConfigError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ConfigError(message)


def read(path):
    return yaml.safe_load(path.read_text(encoding='utf-8'))


def documents(path):
    return [doc for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if doc]


def public_values(data, name):
    for key, value in data.items():
        require(isinstance(value, str) and not SENSITIVE.search(key)
                and not re.search(r'://[^/\s]*@', value), f'{name}: invalid public field {key}')
    return data


def app_config(app):
    spec = read(K8S / app / 'kustomization.yaml')
    name = app + '-runtime'
    generators = [g for g in spec['configMapGenerator'] if g['name'] == name]
    require(len(generators) == 1 and 'deployment.yaml' in spec['resources']
            and not spec.get('generatorOptions', {}).get('disableNameSuffixHash')
            and not generators[0].get('options', {}).get('disableNameSuffixHash'), f'{app}: runtime generator')
    data = {}
    for line in generators[0]['literals']:
        key, sep, value = line.partition('=')
        require(sep and key not in data and value.strip(), f'{app}: invalid or duplicate literal {key}')
        data[key] = value
    return public_values(data, name)


def validate_run(doc, *, resumed=False):
    meta, data = doc['metadata'], doc['data']
    name = meta['name']
    require(doc['kind'] == 'ConfigMap' and meta.get('namespace', 'default') == 'default'
            and re.fullmatch(r'[a-z0-9][a-z0-9-]*', name), 'invalid run ConfigMap')
    public_values(data, name)
    run = data['RUN_ID']
    require(re.fullmatch(r'[a-z0-9][a-z0-9-]*', run), 'invalid RUN_ID')
    topics = [data['ACTION_TOPIC'], data['REFINED_TOPIC']]
    require(topics[0] != topics[1] and all(
        re.fullmatch(r'[a-zA-Z0-9._-]{1,249}', t) and t not in ('.', '..') for t in topics),
        'missing, invalid or duplicate Kafka topics')
    if resumed:
        require(name != RUN_MAP and run != 'nov-sample-01' and RETENTION in data and OFFSET in data,
                'resumed run needs a dedicated map, retention and offsets')
    validate_replay_speed(float(data['DATA06_REPLAY_SPEED']), int(data.get(RETENTION, DEFAULT_RETENTION_SECONDS)))
    if OFFSET in data:
        offsets = json.loads(data[OFFSET])
        require(isinstance(offsets, dict) and set(topics) <= offsets.keys(), 'missing topic offsets')
        for topic in topics:
            parts = offsets[topic]
            require(isinstance(parts, dict) and parts and set(parts) == set(map(str, range(len(parts))))
                    and all(type(n) is int and n >= 0 for n in parts.values()), 'invalid partition offsets')
        require(offsets[topics[0]].keys() == offsets[topics[1]].keys(), 'partition sets differ')


def active_workloads(rules):
    """A service awaiting its manifest is optional only while the file is absent."""
    for name, rule in rules.items():
        if rule.get('optional') and not (K8S / rule['file']).exists():
            continue
        yield name, rule


def workload(name, rule):
    docs = documents(K8S / rule['file'])
    if name == 'airflow-task-template':
        template, = [doc for doc in docs if doc['kind'] == 'ConfigMap'
                     and doc['metadata']['name'] == 'airflow-executor']
        pod = yaml.safe_load(template['data']['pod_template_file.yaml'])
        require(pod['metadata']['name'] == name, 'wrong task template')
        return pod['spec']
    matching = [doc for doc in docs if doc['kind'] in ('Deployment', 'Job') and
                doc['metadata'].get('name', doc['metadata'].get('generateName', '').rstrip('-')) == name]
    require(len(matching) == 1, f"{rule['file']}: expected a single workload named {name}")
    obj = matching[0]
    if 'kind' in rule:
        require(obj['kind'] == rule['kind'] and obj['metadata'].get('name') == name,
                f"{name}: expected {rule['kind']} with an explicit name")
    return obj['spec']['template']['spec']


class PodInputs(NamedTuple):
    maps: dict
    secrets: dict
    gitops: bool = False


def check_map_keys(name, rule, env, inputs):
    maps = inputs.maps
    for cm, keys in rule.get('config', {}).items():
        for key in keys:
            ref = env.get(key, {}).get('valueFrom', {}).get('configMapKeyRef', {})
            if inputs.gitops and cm not in maps:
                require(ref == {'name': cm, 'key': key} or ref == {'name': cm, 'key': key, 'optional': False},
                        f'{name}: wrong external reference {cm}/{key}')
                require('value' not in env[key], f'{name}: shadowed reference')
                continue
            optional = cm == RUN_MAP and key in (OFFSET, RETENTION)
            require(ref.get('name') == cm and ref.get('key') == key and 'value' not in env[key]
                    and ref.get('optional', False) == optional, f'{name}: wrong reference {cm}/{key}')
            if not optional or key in maps[cm]:
                require(maps[cm].get(key, '').strip(), f'{name}: missing {cm}/{key}')


def check_web_inputs(name, env, inputs):
    maps = inputs.maps
    if name in ('frontend', 'backend'):
        runtime = name + '-runtime'
        mode = 'SCREEN_BEHAVIOR_SCOPE' if name == 'frontend' else 'REC_FALLBACK_LIVE_RUN_ID'
        for key in ('REC_HOME_EXPLORATION_ENABLED', mode):
            if inputs.gitops and key in env:
                ref = env[key].get('valueFrom', {}).get('configMapKeyRef', {})
                require('value' not in env[key] and ref.get('name') == runtime and ref.get('key') == key
                        and (not ref.get('optional') or key == 'REC_FALLBACK_LIVE_RUN_ID')
                        and (maps[runtime].get(key, '').strip() or ref.get('optional')),
                        f'{name}: conflicting runtime binding {key}')
                continue
            require(key not in env and maps[runtime].get(key, '').strip(),
                    f'{name}: {key} must come only from {runtime} via envFrom')


def check_secret_keys(name, rule, env, secrets):
    for key, (secret, field) in rule.get('secretKeys', {}).items():
        ref = env.get(key, {}).get('valueFrom', {}).get('secretKeyRef', {})
        require(ref.get('name') == secret and ref.get('key') == field and not ref.get('optional')
                and field in secrets[secret] and 'value' not in env[key], f'{name}: wrong Secret for {key}')


def check_airflow_inputs(name, pod, inputs, sources):
    maps = inputs.maps
    containers = pod['containers']
    if name in ('airflow', 'airflow-task-template'):
        for component in containers + pod.get('initContainers', []):
            direct = {item['name']: item for item in component.get('env', [])}
            require(not {'ML_REQUIRE_CUTOFF_MANIFESTS', 'ML_SHARED_QUALITY_CHECKER_ROOT'} & direct.keys(),
                    'Airflow: explicit env shadows training policy')
            if inputs.gitops and name == 'airflow-task-template' and component['name'] == 'base':
                require(direct.get('ML_TRAINING_GIT_COMMIT') == {
                    'name': 'ML_TRAINING_GIT_COMMIT', 'value': maps['airflow-worker-release']['gitCommit']
                }, 'Airflow: rendered commit differs from release')
            elif name == 'airflow-task-template' and component['name'] == 'base':
                require(direct.get('ML_TRAINING_GIT_COMMIT') == {'name': 'ML_TRAINING_GIT_COMMIT', 'value': ''},
                        'Airflow: use the release commit in the worker template')
            else:
                require('ML_TRAINING_GIT_COMMIT' not in direct, 'Airflow: explicit env shadows release commit')
    if name == 'airflow':
        for component in containers + pod['initContainers']:
            require(component['envFrom'] == sources, 'airflow: inconsistent service inputs')


def check_secret_mounts(name, rule, pod, secrets):
    containers = pod['containers']
    require({'name': 'team5-dockerhub'} in pod['imagePullSecrets'], f'{name}: registry Secret')
    for secret in rule.get('mounts', []):
        volume, = [v for v in pod['volumes'] if v.get('secret', {}).get('secretName') == secret]
        keys = {item['key'] for item in volume['secret']['items']}
        require(set(secrets[secret]) <= keys, f'{name}: missing key in {secret}')
        require(any(m['name'] == volume['name'] and m.get('readOnly')
                    for c in containers + pod.get('initContainers', []) for m in c.get('volumeMounts', [])),
                f'{name}: missing read-only mount for {secret}')


def check_pod(name, rule, pod, *bindings, gitops=False, **named_sources):
    inputs = PodInputs(*bindings, gitops=gitops, **named_sources)
    containers = pod['containers']
    selected = [c for c in containers if c['name'] == rule['container']]
    require(len(selected) == 1, f"{name}: expected a single {rule['container']} container")
    container = selected[0]
    entries = container.get('env', [])
    env = {v['name']: v for v in entries}
    require(len(env) == len(entries), f'{name}: duplicate env')
    for key, item in env.items():
        if SENSITIVE.search(key):
            require('secretKeyRef' in item.get('valueFrom', {}), f'{name}: {key} must come from a Secret')
    check_map_keys(name, rule, env, inputs)
    check_web_inputs(name, env, inputs)
    check_secret_keys(name, rule, env, inputs.secrets)
    sources = container.get('envFrom', [])
    expected = rule.get('secretFrom')
    if expected:
        require(any(s.get('secretRef') == {'name': expected} for s in sources),
                f'{name}: missing Secret {expected}')
    for cm in rule.get('configFrom', []):
        require(cm in inputs.maps and any(s.get('configMapRef') == {'name': cm} for s in sources),
                f'{name}: missing ConfigMap {cm}')
    check_airflow_inputs(name, pod, inputs, sources)
    check_secret_mounts(name, rule, pod, inputs.secrets)


def check_app(name, values, pod, *, root=None):
    root = root or K8S
    errors = web_policy.mode_errors(name, values)
    require(not errors, f"{name}: invalid web settings ({', '.join(errors)})")
    if name == 'frontend':
        require(values['DATA06_INTEREST_STORAGE_FORMAT'] == 'compressed', 'frontend storage format')
        return
    require(values['CONVERSION_BUNDLE_REFRESH_SECONDS'].isdecimal()
            and int(values['CONVERSION_BUNDLE_REFRESH_SECONDS']) > 0, 'invalid conversion refresh interval')
    selector = read(root / 'backend/ranking-selection.yaml')
    volume, = [v for v in pod['volumes'] if v['name'] == 'ranking-selection']
    mount, = [m for c in pod['containers'] if c['name'] == 'fastapi'
              for m in c['volumeMounts'] if m['name'] == 'ranking-selection']
    expected = values['REC_RANKING_SELECTION_SHA256']
    require(mount.get('readOnly') and values['REC_RANKING_SELECTION_FILE'] ==
            mount['mountPath'] + '/serving-selection.json', 'legacy selection mount')
    require(volume['configMap']['name'] == selector['metadata']['name']
            and 'ranking-selection.yaml' in read(root / 'backend/kustomization.yaml')['resources'],
            'legacy selection ConfigMap')
    content = base64.b64decode(selector['binaryData']['serving-selection.json'], validate=True)
    require(hashlib.sha256(content).hexdigest() == expected, 'legacy selection SHA-256 mismatch')


def check_worker_bindings(kustomization):
    # The Jenkins plan pod has Python but no kubectl. Check all three release
    # bindings here as well as checking the rendered resources in local tests.
    base = r'data.pod_template_file\.yaml.spec.containers.[name=base]'
    expected = {
        ('airflow-config', 'data.ML_TRAINING_GIT_COMMIT'): 'data.gitCommit',
        ('airflow-executor', base + '.image'): 'data.image',
        ('airflow-executor', base + '.env.[name=ML_TRAINING_GIT_COMMIT].value'): 'data.gitCommit',
    }
    found = set()
    for binding in kustomization.get('replacements', []):
        for target in binding['targets']:
            for path in target['fieldPaths']:
                key = (target['select'].get('name'), path)
                if key not in expected:
                    continue
                require(key not in found and target['select']['kind'] == 'ConfigMap' and binding['source'] == {
                    'kind': 'ConfigMap', 'name': 'airflow-worker-release', 'fieldPath': expected[key]
                }, 'Airflow: wrong worker release source')
                found.add(key)
    require(found == set(expected), 'Airflow: missing worker image or commit binding')


def check_airflow(maps):
    release = maps['airflow-worker-release']
    commit = release['gitCommit']
    require(re.fullmatch('[0-9a-f]{40}', commit) and re.fullmatch(
        'seonghyeonjo2/final-project:ml-train-sha-' + commit + r'@sha256:[0-9a-f]{64}',
        release['image']), 'Airflow worker image and gitCommit differ')
    require(maps['airflow-training'].get('ML_REQUIRE_CUTOFF_MANIFESTS') == '1',
            'Airflow: cutoff input manifests are required')
    require(maps['airflow-training'].get('ML_SHARED_QUALITY_CHECKER_ROOT') == '/opt/mlo/data-pipeline',
            'Airflow: use the quality checker bundled in the image')
    require(maps['airflow-config'].get('ML_TRAINING_GIT_COMMIT') == '',
            'Airflow: let the worker release supply the training Git commit')
    require(maps['airflow-control-config']['AIRFLOW__CORE__EXECUTOR'] == 'KubernetesExecutor',
            'Airflow executor')
    for key in ('MODEL_BUCKET', 'MODEL_PREFIX', 'MODEL_VERSION_API', 'AWS_ENDPOINT_URL_S3'):
        require(maps['airflow-training'].get(key, '').strip(), f'airflow-training: missing {key}')


def check(group, run=None, inventory=None):
    contract = read(HERE / 'contracts.yaml')
    secrets = contract['secrets']
    maps = {}
    if group in ('frontend', 'backend'):
        maps[group + '-runtime'] = app_config(group)
    if group in ('backend', 'pipeline'):
        pipeline = read(K8S / 'onprem/pipeline-config.yaml')
        require(pipeline['kind'] == 'ConfigMap' and pipeline['metadata']['name'] == 'pipeline-config',
                'pipeline-config must be a ConfigMap')
        maps['pipeline-config'] = public_values(pipeline['data'], 'pipeline-config')
    if group == 'pipeline':
        sample = read(K8S / 'onprem/redis-consumer-run.yaml')
        require(sample['metadata']['name'] == RUN_MAP, 'sample run ConfigMap name')
        validate_run(sample)
        if run is not None:
            validate_run(run, resumed=True)
        maps[RUN_MAP] = (run or sample)['data']
        storage = read(K8S / 'delta/storage.yaml')
        maps[storage['metadata']['name']] = storage['data']
        for key in ('DATA06_INTEREST_STORAGE_FORMAT', 'DATA06_USER_STATE_STORAGE_FORMAT'):
            require(maps['pipeline-config'][key] == 'compressed', f'{key}: expected compressed')
    if group == 'airflow':
        for filename in ('components.yaml', 'worker-release.yaml'):
            for doc in documents(K8S / 'airflow' / filename):
                if doc['kind'] == 'ConfigMap':
                    cm = doc['metadata']['name']
                    maps[cm] = public_values(doc['data'], cm)
        check_airflow(maps)
        check_worker_bindings(read(K8S / 'airflow/kustomization.yaml'))
    if group != 'pipeline':
        spec = read(K8S / f'ci-cd/argocd/apps/{group}.yaml')['spec']
        if group == 'airflow':
            try:
                airflow_policy.check_application(spec)
            except airflow_policy.PolicyError as exc:
                raise ConfigError(str(exc)) from exc
        source = spec['source']
        require(source['targetRevision'] == 'dev' and source['path'] == f'infra/srcs/kubernetes/{group}',
                f'{group}: wrong Argo CD source')

    required = {'team5-dockerhub': set(secrets['team5-dockerhub'])}
    for name, rule in active_workloads(contract['groups'][group]):
        pod = workload(name, rule)
        check_pod(name, rule, pod, maps, secrets)
        try:
            validate_images(name, pod)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if name in ('frontend', 'backend'):
            check_app(name, maps[name + '-runtime'], pod)
        for secret in rule.get('mounts', []) + ([rule['secretFrom']] if rule.get('secretFrom') else []):
            required.setdefault(secret, set()).update(secrets[secret])
        for secret, key in rule.get('secretKeys', {}).values():
            required.setdefault(secret, set()).add(key)
    if inventory is not None:
        for name, keys in required.items():
            supplied = inventory.get(name, [])
            require(isinstance(supplied, list) and keys.issubset(set(supplied)), f'{name}: missing Secret keys')
    return required


def run_patch(name, run):
    """Only select a run. Do not emit a full Deployment, replay Job, image or checkpoint."""
    rules = read(HERE / 'contracts.yaml')['groups']['pipeline'][name]
    config = run['metadata']['name']
    env = [{'name': key, 'valueFrom': {'configMapKeyRef': {'name': config, 'key': key, 'optional': False}}}
           for key in rules['config'][RUN_MAP]]
    return {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': name},
            'spec': {'template': {'spec': {'containers': [{'name': rules['container'], 'env': env}]}}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', nargs='?', choices=(*GROUPS, 'all'), default='all')
    parser.add_argument('--secret-keys', type=Path, help='YAML map of Secret name to key names only')
    parser.add_argument('--run-config', type=Path, help='resumed run ConfigMap, never Secret values')
    parser.add_argument('--patch', choices=('redis-consumer', 'spark-decision', 'delta-loader'))
    args = parser.parse_args()
    if args.run_config and args.group != 'pipeline':
        parser.error('--run-config requires pipeline')
    if args.patch and not args.run_config:
        parser.error('--patch requires --run-config')
    run = read(args.run_config) if args.run_config else None
    keys = read(args.secret_keys) if args.secret_keys else None
    if args.run_config:
        require(isinstance(run, dict), 'empty run config')
    if args.secret_keys:
        require(isinstance(keys, dict) and all(
            isinstance(items, list) and all(isinstance(k, str) for k in items)
            for items in keys.values()), 'use Secret names and key lists only')
    for group in GROUPS if args.group == 'all' else [args.group]:
        check(group, run, keys)
        print(f'{group}: configuration OK (offline, Secret '
              + ('key names checked)' if keys is not None else 'references only)'), file=sys.stderr)
    if args.patch:
        print(yaml.safe_dump(run_patch(args.patch, run), sort_keys=False), end='')


if __name__ == '__main__':
    try:
        main()
    except (yaml.YAMLError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        # Parser errors may include the source line. Never print input values.
        reason = str(exc) if isinstance(exc, ConfigError) else type(exc).__name__
        sys.exit('Configuration rejected: ' + reason)
