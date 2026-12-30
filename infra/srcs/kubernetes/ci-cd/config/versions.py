"""Offline release checks. The optional snapshot is a sanitized audit export."""
import argparse
import json
from pathlib import Path
import re

K8S = Path(__file__).resolve().parents[2]
REGISTRY = 'seonghyeonjo2/final-project'
# Both observed indexes list this same linux/amd64 manifest.
NGINX_AMD64 = 'sha256:e34b30a4e3653605a212b827a52133b54fb40b187547e5899ecd5f0cbe5f9e90'
NGINX_INDEXES = {
    'sha256:f0727776f9401cbf050049551a438f4a5343b007220b14c9432af54a0bb9a849',
    'sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce',
}
ROLES = {
    'frontend': 'web', 'cart-worker': 'web',
    'backend': 'api', 'conversion-request-worker': 'conversion-worker',
    'redis-consumer': 'data06', 'event-replay': 'data06', 'live-decision': 'data06',
    'spark-decision': 'spark-stream', 'delta-loader': 'spark-stream',
    'feedback-bronze-1216': 'spark-stream',
    'day-close': 'daily-batch', 'airflow': 'airflow-control', 'mlflow': 'mlflow',
    'airflow-task-template': 'ml-train', 'cloudflared': 'cloudflared',
}


def validate_container_image(name, container, image, gitops):
    role = 'api' if (name, container) == ('redis-consumer', 'provide-prometheus-client') else ROLES[name]
    prefix = re.escape(REGISTRY + ':' + role) + r'-(?:sha-[0-9a-f]{7}|v[0-9]+)'
    if gitops and name == 'live-decision':
        prefix = re.escape(REGISTRY + ':data06-sha-') + r'[0-9a-f]{7}'
    elif gitops and name == 'spark-decision':
        if image == 'seonghyeonjo2/final-project:spark-decision-313-483bbb95-d49cc49a@sha256:9ae893cd19eaeb1b141baace730980579af997690c4fb54f31fd5e7a3bd3cae8':
            return
        prefix = re.escape(REGISTRY + ':spark-decision-sha-') + r'[0-9a-f]{7}'
    elif name in ('conversion-request-worker', 'feedback-bronze-1216'):
        # Only the audited transition image may use a non-CI tag.
        if name == 'conversion-request-worker' and image == 'seonghyeonjo2/final-project:conversion-worker-258-13c31b88f54f@sha256:de092f88706da7528731f4ac2ab66cf11a396c27c5592f29d6a8fe9a9f86cdd6':
            return
        prefix = re.escape(REGISTRY + ':' + role) + r'-sha-[0-9a-f]{7}'
    elif (name, container) == ('frontend', 'nginx'):
        prefix = r'nginx:stable-alpine'
    elif container == 'envoy' and name in ('frontend', 'cloudflared'):
        prefix = r'envoyproxy/envoy:v[0-9]+\.[0-9]+\.[0-9]+'
    elif (name, container) == ('cloudflared', 'cloudflared'):
        prefix = r'cloudflare/cloudflared:[0-9]+\.[0-9]+\.[0-9]+'
    if not re.fullmatch(prefix + '@sha256:[0-9a-f]{64}', image):
        raise ValueError(f'{name}/{container}: unexpected repository, tag or missing digest')


def validate_images(name, pod, *, gitops=False):
    """Check every container, including copy-static, migrate, and day-close init steps."""
    if name == 'airflow-task-template':
        # Kustomize must fill this from the separately checked release.
        if pod['containers'][0]['image'] != '':
            raise ValueError('Airflow task image must come from the worker release')
        return
    containers = pod.get('initContainers', []) + pod['containers']
    refs = {c['name']: c['image'] for c in containers}
    if len(refs) != len(containers):
        raise ValueError(f'{name}: duplicate container name')
    for container, image in refs.items():
        validate_container_image(name, container, image, gitops)
    if name == 'frontend' and (refs['django'] != refs['copy-static'] or 'nginx' not in refs):
        raise ValueError('frontend: inconsistent static assets or missing nginx')
    if name in ('day-close', 'airflow') and len(set(refs.values())) != 1:
        raise ValueError(f'{name}: init and service images differ')
    if name in ('spark-decision', 'delta-loader'):
        driver, = [c for c in containers if c['name'] == 'driver']
        var = 'SPARK_IMAGE' if name == 'spark-decision' else 'DELTA_IMAGE'
        values = [e.get('value') for e in driver['env'] if e['name'] == var]
        if values != [refs['driver']] or f'spark.kubernetes.container.image=$({var})' not in driver['args']:
            raise ValueError(f'{name}: driver and executor images differ')


def same_digest(expected, observed):
    if '@' not in observed:
        return False
    repo, digest = expected.split('@')
    observed_repo, actual = observed.removeprefix('docker.io/').split('@')
    if repo == 'nginx:stable-alpine':
        return observed_repo in ('library/nginx', 'nginx') and (
            actual == digest or (digest == NGINX_AMD64 and actual in NGINX_INDEXES))
    return observed_repo == repo.split(':')[0] and actual == digest


def compare_deployment(name, refs, snapshot):
    key = 'default/Deployment/' + name
    deployment = snapshot['inventory'][key]
    pods = [p for k, p in snapshot['status'].items()
            if k.startswith('default/Pod/') and p.get('phase') == 'Running'
            and any(re.fullmatch(re.escape(name) + '-[a-z0-9]+', owner) for owner in p.get('owners', []))]
    if not pods or len(pods) != deployment['replicas']:
        raise ValueError(f'{name}: incomplete or transitioning pod set')
    for container, image in refs.items():
        desired = deployment['containers'][container]['image']
        if desired not in (image, image.split('@')[0]):
            raise ValueError(f'{name}/{container}: deployment tag or digest differs')
        for pod in pods:
            _, actual, ready, _ = pod['images'][container]
            if not ready or not same_digest(image, actual):
                raise ValueError(f'{name}/{container}: missing ready pod or different image ID')
    return len(pods)


def compare_job(name, refs, snapshot):
    # The original sample Job may outlive multiple named replay runs.
    jobs = [(s['completionTime'], k) for k, s in snapshot['status'].items()
            if k.startswith('default/Job/' + name + '-') and s.get('succeeded') and s.get('completionTime')]
    if not jobs:
        raise ValueError(f'{name}: no completed run')
    _, latest = max(jobs)
    containers = snapshot['inventory'][latest]['containers']
    for container, image in refs.items():
        observed = containers[container]['image']
        if observed != image and not same_digest(image, observed):
            raise ValueError(f'{latest}/{container}: completed Job digest differs')
    extra = sorted(containers.keys() - refs.keys())
    if extra:
        print(name, 'run-specific containers outside base:', ', '.join(extra))
    return latest.split('/')[-1]


def airflow_override_warnings(app):
    """Saved audit data includes selectors and patch paths, not the patch bodies."""
    from airflow_policy import PolicyError, check_ignore_rules, check_paths, protected_map

    if not app:
        return ['Airflow Application was not captured']
    warnings = []
    try:
        check_ignore_rules(app.get('ignore'), app.get('syncOptions'))
    except PolicyError as exc:
        warnings.append(str(exc))
    for patch in app.get('patches', []):
        target = patch.get('target') or {}
        try:
            if protected_map(target):
                check_paths(target['name'], patch['paths'])
        except PolicyError:
            warnings.append('Review ConfigMap patch for ' + target.get('name', 'unspecified target'))
    return warnings


def compare_worker(config, snapshot):
    release = config['airflow-worker-release']
    inventory = snapshot['inventory']
    if (inventory['default/ConfigMap/airflow-worker-release']['values'] != release
            or inventory['default/ConfigMap/airflow-executor']['executorImage'] != [release['image']]
            or inventory['default/ConfigMap/airflow-config']['values']['ML_TRAINING_GIT_COMMIT'] != release['gitCommit']
            or inventory['default/ConfigMap/airflow-training']['values']['ML_REQUIRE_CUTOFF_MANIFESTS']
            != config['airflow-training']['ML_REQUIRE_CUTOFF_MANIFESTS']):
        raise ValueError('Airflow: worker release, executor, commit or cutoff policy differs')


def compare_bindings(patches, snapshot, *, absent_optional=()):
    """Compare the historical component separately from the deployable defaults."""
    inventory = snapshot['inventory']
    workloads = {key.split('/')[-1]: spec for key, spec in inventory.items()
                 if key.startswith('default/Deployment/') and key.split('/')[-1] in ROLES}
    code = set()
    for name, workload in workloads.items():
        for volume, source in workload['volumes'].items():
            if not isinstance(source, dict) or 'name' not in source:
                continue
            if (name, volume) == ('airflow', 'dags'):  # Generated by the base Kustomization.
                continue
            cm = inventory['default/ConfigMap/' + source['name']]
            if any(key.endswith('.py') for key in cm['keys']):
                code.add((name, volume, source['name']))
    bound = set()
    for patch in patches:
        name = patch['metadata']['name']
        actual = workloads[name]
        pod = patch['spec']['template']['spec']
        if patch['spec'].get('replicas', actual['replicas']) != actual['replicas']:
            raise ValueError(f'{name}: replica count differs')
        for volume in pod['volumes']:
            if 'configMap' in volume:
                cm = volume['configMap']['name']
                if not inventory['default/ConfigMap/' + cm]['immutable']:
                    raise ValueError(f'{name}: mutable code ConfigMap')
                bound.add((name, volume['name'], cm))
        for c in pod.get('initContainers', []) + pod['containers']:
            old = actual['containers'][c['name']]
            for field in ('resources', 'image'):
                if field in c and old[field] != c[field]:
                    raise ValueError(f'{name}: different {field}')
            for mount in c['volumeMounts']:
                link = [mount['name'], mount.get('subPath', ''), mount.get('readOnly', False)]
                if old['mounts'].get(mount['mountPath']) != link:
                    raise ValueError(f'{name}: different mount')
            for entry in c.get('env', []):
                if 'valueFrom' in entry:
                    ref = entry['valueFrom']['configMapKeyRef']
                    observed = old['env'][entry['name']]['configMapKeyRef']
                    if any(ref[k] != observed[k] for k in ('name', 'key')) or ref.get('optional'):
                        raise ValueError(f'{name}: different run ConfigMap reference')
    # The snapshot can predate a service's optional manifest. Keep its code
    # mounts visible, without claiming they were checked against a local file.
    for name in sorted(absent_optional):
        external = {entry for entry in code if entry[0] == name}
        if external:
            print(name, 'snapshot only, optional manifest missing. Unverified code mounts:', len(external))
            code -= external
    if code != bound:
        raise ValueError('Python ConfigMap bindings differ from the comparison component')
    return sorted({name for name, _, _ in code})


def main():
    import check
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, help='local audit live.json, never a kubeconfig')
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text(encoding='utf-8-sig')) if args.snapshot else None
    tunnel = check.read(K8S / 'cloudflared/deployment.yaml')['spec']['template']['spec']
    validate_images('cloudflared', tunnel)
    if snapshot is not None:
        refs = {c['name']: c['image'] for c in tunnel['containers']}
        print('cloudflared matching pods', compare_deployment('cloudflared', refs, snapshot))
    groups = check.read(check.HERE / 'contracts.yaml')['groups']
    absent_optional = set()
    for group, rules in groups.items():
        check.check(group)
        active = dict(check.active_workloads(rules))
        absent_optional.update(rules.keys() - active.keys())
        for name, rule in active.items():
            if name == 'airflow-task-template':
                continue
            pod = check.workload(name, rule)
            refs = {c['name']: c['image'] for c in pod.get('initContainers', []) + pod['containers']}
            if snapshot is not None:
                if name in ('event-replay', 'day-close'):
                    print(name, 'completed Job', compare_job(name, refs, snapshot))
                else:
                    print(name, 'matching pods', compare_deployment(name, refs, snapshot))
    if snapshot is not None:
        config = {d['metadata']['name']: d['data'] for path in ('components.yaml', 'worker-release.yaml')
                  for d in check.documents(K8S / 'airflow' / path) if d['kind'] == 'ConfigMap'}
        compare_worker(config, snapshot)
        print('Airflow release and cutoff values match', snapshot['start'])
        app = snapshot['inventory'].get('argocd/Application/airflow')
        for warning in airflow_override_warnings(app):
            print('Airflow snapshot review:', warning)
        patches = check.documents(check.HERE / 'observed-20261217/bindings.yaml')
        matched = compare_bindings(patches, snapshot, absent_optional=absent_optional)
        print('Code overrides in comparison component only:', ', '.join(matched))
    print('Image references verified. Runtime overrides and deployment health require a separate review.')


if __name__ == '__main__':
    main()
