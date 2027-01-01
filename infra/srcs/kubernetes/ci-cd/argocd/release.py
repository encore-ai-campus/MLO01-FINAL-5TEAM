"""Resolve a CI candidate into an offline Argo CD plan. No cluster or SSH client here."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

import deployment_policy
import image_release as images


HERE = Path(__file__).resolve().parent
K8S = HERE.parents[1]
ROOT = K8S.parents[2]
# These apps require an explicit opt-in and runtime checks in deploy-image.sh.
PENDING = {'redis-consumer', 'spark', 'spark-nov-full', 'delta', 'feedback-bronze-1216'}
PATHS = {'spark-nov-full': 'overlays/spark-nov-full', 'feedback-bronze-1216': 'feedback',
         'airflow-task-release': 'airflow/task'}
GITOPS_URL = 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git'
GITOPS_PATHS = {'spark-nov-full': 'spark', 'feedback-bronze-1216': 'feedback'}
TEMPLATES = {'airflow-task-release': 'airflow-task-release', 'replay': 'replay-template',
             'day-close': 'day-close-template'}
# Target -> (Deployment, ordered container names). Init containers precede the main containers.
WORKLOADS = {
    'cart-worker': [('cart-worker', ['cart-worker'])],
    'conversion-request-worker': [('conversion-request-worker', ['worker'])],
    'mlflow': [('mlflow', ['mlflow'])],
    'live-decision': [('live-decision', ['live-decision'])],
    'redis-consumer': [('redis-consumer', ['redis-consumer']), ('redis-recovery-watcher', ['watcher'])],
    'spark': [('spark-decision', ['driver'])],
    'spark-nov-full': [('spark-decision', ['driver'])],
    'delta': [('delta-loader', ['driver'])],
    'feedback-bronze-1216': [('feedback-bronze-1216', ['feedback'])],
    'airflow': [('airflow', ['migrate', 'api', 'scheduler', 'dag-processor'])],
}
# Both the worker-release ConfigMap and the scheduler belong to the same Application.
APP = deployment_policy.APP
# Never sync two Applications owning the same spark-decision Deployment.
ORDER = ['mlflow', 'airflow-task-release', 'airflow', 'backend', 'conversion-request-worker',
         'frontend', 'cloudflared', 'cart-worker', 'day-close', 'replay', 'redis-consumer', 'live-decision', 'spark',
         'spark-nov-full', 'delta', 'feedback-bronze-1216']
EXECUTOR = {'spark': (2, 'SPARK_IMAGE'), 'spark-nov-full': (0, 'SPARK_IMAGE'), 'delta': (2, 'DELTA_IMAGE')}


def replace_image(slot, name, image, field='image'):
    return [{'op': 'test', 'path': slot + '/name', 'value': name},
            {'op': 'replace', 'path': slot + '/' + field, 'value': image}]


def updates(target, image):
    if target in ('frontend', 'backend', 'airflow-worker-release'):
        return [images.manifest_patch(APP.get(target, target), image)]
    if target in TEMPLATES:
        return [({'kind': 'ConfigMap', 'name': TEMPLATES[target]},
                 [{'op': 'replace', 'path': '/data/image', 'value': image}])]
    entries = []
    for name, containers in WORKLOADS[target]:
        operations = []
        for index, container in enumerate(containers):
            if container == 'migrate':
                slot = 'initContainers/0'
            else:
                position = index - 1 if name == 'airflow' else index
                slot = f'containers/{position}'
            prefix = '/spec/template/spec/' + slot
            operations.extend(replace_image(prefix, container, image))
            if target in EXECUTOR:
                pos, var = EXECUTOR[target]
                operations.extend(replace_image(f'{prefix}/env/{pos}', var, image, 'value'))
        entries.append(({'kind': 'Deployment', 'name': name}, operations))
    return entries


def load_rules():
    return yaml.safe_load((HERE.parent / 'dispatcher/services.yaml').read_bytes())


def redeployment(candidate):
    redeploy = None
    target = os.environ.get('REDEPLOY_SERVICE')
    if target or 'redeploy' in candidate:
        sys.path.insert(0, str(HERE.parent / 'dispatcher'))
        import recovery
        redeploy = recovery.validate(candidate, target, os.environ.get('CD_REDEPLOY_ENABLED') == 'true',
                                      recovery.success.ROOT, ROOT)
    return target, redeploy


def validate_candidate(candidate, profile):
    sha = candidate['commit']
    if ('gitops_revision' in candidate) != (os.getenv('CD_GITOPS_ENABLED') == 'true'):
        raise ValueError('CI and CD GitOps modes differ; regenerate the candidate')
    if (type(candidate['schema']) is not int or candidate['schema'] != 1
            or not re.fullmatch('[a-f0-9]{40}', sha) or profile not in ('spark', 'spark-nov-full', 'operator')):
        raise ValueError('invalid candidate schema, commit or Spark profile')
    return sha


def data_targets(candidate, entry, registered):
    if 'gitops_revision' not in candidate:
        return [name for name in registered if name not in ('live-decision', 'live-redis-consumer')]
    import pending_cd
    return pending_cd.published_scope(candidate['commit'], entry, registered)


def select_images(candidate, roles, selected, feedback):
    sha = candidate['commit']
    for role, entry in candidate['images'].items():
        spec = roles[role]
        targets = list(spec['targets'])
        if feedback:
            targets.extend(spec.get('optional_targets', {}))
        length = 40 if role == 'ml-train' else 7
        image = entry['image']
        expected = f'{images.REPO}:{role}-sha-{sha[:length]}@sha256:'
        if not re.fullmatch(re.escape(expected) + '[a-f0-9]{64}', image):
            raise ValueError('unexpected registry, image role, commit or digest')
        if role == 'data06':
            targets = data_targets(candidate, entry, targets)
        if not isinstance(entry['targets'], list) or sorted(entry['targets']) != sorted(targets):
            raise ValueError('candidate targets differ from this checkout')
        for target in targets:
            selected.setdefault(APP.get(target, target), {})[target] = image


def select_manifests(candidate, rules, selected, feedback):
    manifests = candidate['manifests']
    if not isinstance(manifests, list) or not set(manifests) <= rules['manifests'].keys():
        raise ValueError('unknown manifest')
    if 'feedback-bronze-1216' in manifests and not feedback:
        raise ValueError('missing feedback Deployment')
    review = []
    for name in manifests:
        if name == 'cloudflared' and 'gitops_revision' not in candidate and not (K8S / 'cloudflared/kustomization.yaml').is_file():
            review.append(name)
        elif name in ORDER:
            selected.setdefault(name, {})
        else:
            review.append(name)
    if set(selected) - set(ORDER):
        raise ValueError('missing CD mapping')
    return review


def application_actions(selected, profile, streams):
    apps = {}
    for name in ORDER:
        if name not in selected:
            continue
        action = 'sync'
        if name in PENDING or name == 'live-decision':
            action = 'guarded' if streams and selected[name] else 'hold-stream'
        if name in ('spark', 'spark-nov-full') and name != profile:
            action = 'inactive-profile'
        if profile == 'operator' and name == 'delta':
            action = 'inactive-profile'
        # The daily worker has no bootstrapped image in Git. Do not publish a placeholder.
        if name == 'airflow-task-release' and not selected[name]:
            action = 'needs-task-image'
        apps[name] = {'action': action, 'images': selected[name],
                      'path': PATHS.get(name, name),
                      'template_only': name in TEMPLATES}
    return apps


def attach_dags(candidate, apps):
    if 'dags' in candidate:
        manifests = candidate['manifests']
        sys.path.insert(0, str(HERE.parent / 'dispatcher'))
        import dag_bundle
        if ('gitops_revision' not in candidate or manifests != ['airflow']
                or 'airflow' not in candidate.get('checks', [])
                or candidate['dags'] != dag_bundle.hashes(K8S / 'airflow/dags')):
            raise ValueError('Unverified Airflow DAG candidate')
        apps['airflow']['dags'] = candidate['dags']


def build_plan(candidate, *, feedback, profile='spark', streams=False):
    target, redeploy = redeployment(candidate)
    sha = validate_candidate(candidate, profile)
    pin = deployment_policy.backend_revision()
    if pin and (sha != pin or 'api' not in candidate['images']):
        raise ValueError('Expected reviewed backend image candidate')
    rules = load_rules()
    if 'gitops_revision' in candidate:
        feedback = True
    roles = {v['image']: v for v in rules['pipelines'].values()}
    selected = {}
    if redeploy:
        if target == 'feedback-bronze-1216' and not feedback:
            raise ValueError('missing feedback Deployment')
        selected[APP.get(target, target)] = {target: redeploy['image']}
    select_images(candidate, roles, selected, feedback)
    # Verify the complete shared-image receipt before separating manual-only consumers.
    manual = {name: selected.pop(name) for name in REGISTRATION_ONLY.intersection(selected)}
    review = select_manifests(candidate, rules, selected, feedback)
    apps = application_actions(selected, profile, streams)
    for name, images_by_target in manual.items():
        apps[name] = dict(action='hold-cutover', images=images_by_target, path=None, template_only=False)
    attach_dags(candidate, apps)
    result = {'commit': sha, 'applications': apps, 'manual_manifests': sorted(review)}
    if 'gitops_revision' in candidate:
        baseline = candidate['gitops_revision']
        if not isinstance(baseline, str) or not re.fullmatch('[0-9a-f]{40}', baseline):
            raise ValueError('Invalid GitOps baseline')
        result['gitops_revision'] = baseline
        # Validate the full CI artifact first, including all consumers of a shared image.
        missing = {deployment_policy.unit(n) for n in deployment_policy.missing_sources(candidate) if n in apps}
        allowed = {n for n in deployment_policy.image_apps() if deployment_policy.unit(n) not in missing}
        for name, item in apps.items():
            if name not in allowed and item['action'] in ('sync', 'guarded'):
                item['action'] = 'hold-cutover'
    if redeploy:
        if next(iter(apps.values()))['action'] not in ('sync', 'guarded'):
            raise ValueError('Service disabled or inactive Spark profile')
        result['redeploy'] = redeploy
    if profile == 'operator' and streams and 'spark-stream' in candidate['images']:
        import operator_cd
        result['suspended_operator'] = operator_cd.plan(candidate)
    return result


def patches(name, item, app):
    entries = [entry for target, ref in item['images'].items() for entry in updates(target, ref)]
    return images.release_patch(app, name, item['path'], entries)


def non_evicted_pods(pods):
    """Exclude only confirmed eviction history, keeping other failures visible."""
    remaining = []
    for pod in pods:
        status = pod.get('status', {})
        if status.get('phase') == 'Failed' and status.get('reason') == 'Evicted':
            continue
        remaining.append(pod)
    return remaining


def pod_ready(pod):
    status = pod.get('status', {})
    ready = [c['status'] for c in status.get('conditions', []) if c['type'] == 'Ready']
    return status.get('phase') == 'Running' and ready == ['True']


def application_file(name):
    return HERE / ('pending' if name in PENDING else 'apps') / (name + '.yaml')


REGISTRATION_ONLY = {'live-redis-consumer'}


def gitops_source(app, name, *, registration=False):
    """Use the same ownership checks for the local registration, promotion and recovery."""
    meta, spec = app['metadata'], app['spec']
    path = 'apps/' + GITOPS_PATHS.get(name, name)
    manual = registration and name in REGISTRATION_ONLY
    if ((name not in ORDER and not manual) or name == 'spark' or meta.get('name') != name
            or meta.get('namespace') != 'argocd' or meta.get('deletionTimestamp')
            or spec.get('project') != 'default' or spec.get('sources')
            or spec.get('source') != dict(repoURL=GITOPS_URL, targetRevision='main', path=path)
            or spec.get('destination') != dict(server='https://kubernetes.default.svc', namespace='default')):
        raise ValueError('GitOps requires the unmodified main source and expected destination: ' + name)
    policy = spec.get('syncPolicy')
    if manual:
        if (policy != {'syncOptions': ['FailOnSharedResource=true']} or 'operation' in app
                or 'ignoreDifferences' in spec or 'sources' in spec):
            raise ValueError('Expected manual GitOps registration only: ' + name)
        return path
    auto = policy.get('automated') if isinstance(policy, dict) else None
    if (not isinstance(auto, dict) or auto.get('enabled', True) is not True
            or any(auto.get(key, False) is not False for key in ('prune', 'selfHeal', 'allowEmpty'))
            or policy.get('syncOptions') != ['FailOnSharedResource=true']
            or spec.get('ignoreDifferences')):
        raise ValueError('GitOps auto-sync policy differs from the reviewed registration: ' + name)
    return path


def registration_paths(wanted=None):
    """A full inventory check is reserved for explicit cutover audits."""
    paths = {}
    for app in yaml.safe_load_all((HERE / 'gitops-main.yaml').read_bytes()):
        name = app['metadata']['name']
        if wanted is not None and name not in wanted:
            continue
        try:
            if name in paths or app.get('kind') != 'Application' or app.get('apiVersion') != 'argoproj.io/v1alpha1':
                raise ValueError('Invalid or duplicate GitOps Application')
            paths[name] = gitops_source(app, name, registration=True)
        except (KeyError, ValueError, TypeError):
            if wanted is None:
                raise
            paths[name] = None
    if wanted is None and set(paths) != (set(ORDER) - {'spark'}) | REGISTRATION_ONLY:
        raise ValueError('Incomplete GitOps registration')
    return paths


def gitops_preview(plan):
    if plan.get('suspended_operator') or plan.get('redeploy'):
        raise ValueError('Unsupported GitOps deployment mode')
    apps = plan['applications']
    active = {name for name, item in apps.items() if item['action'] in ('sync', 'guarded')}
    if REGISTRATION_ONLY.intersection(active):
        raise ValueError('Manual registration cannot be deployed')
    paths = registration_paths(set(apps) if 'gitops_revision' in plan else None)
    # Do not split the scheduler/task or Spark/Delta groups across an incomplete handover.
    blocked = {deployment_policy.unit(name) for name in active if not paths.get(name)}
    for name, item in apps.items():
        item['path'] = paths.get(name)
        if name in active and deployment_policy.unit(name) in blocked:
            item['action'] = 'hold-cutover'
    return plan


def preview(plan):
    if 'gitops_revision' in plan:
        return gitops_preview(plan)
    for name, item in plan['applications'].items():
        app = yaml.safe_load(application_file(name).read_bytes())
        app['metadata']['resourceVersion'] = '0'
        if not (K8S / item['path'] / 'kustomization.yaml').is_file():
            raise ValueError('missing Kustomization: ' + name)
        # Use a synthetic version for local validation. Never reuse it on a cluster.
        patches(name, item, app)
        item['patches'] = [{'target': t, 'patch': json.dumps(ops, separators=(',', ':'))}
                           for target, image in item['images'].items() for t, ops in updates(target, image)]
    return plan


def current_worker(app):
    # A control-only release must not roll back an independently deployed training image.
    release = yaml.safe_load((K8S / 'airflow/worker-release.yaml').read_bytes())['data']
    overrides = (app['spec']['source'].get('kustomize') or {}).get('patches', [])
    for patch in overrides:
        if (patch.get('target') or {}).get('name') == 'airflow-worker-release':
            ops = json.loads(patch['patch'])
            ref = ops[0]['value']
            target, expected = images.manifest_patch('airflow', ref)
            if target != patch['target'] or ops != expected:
                raise ValueError('unexpected worker release patch')
            release = {'image': ref, 'gitCommit': ops[1]['value']}
    if images.image_commit('airflow', release['image']) != release['gitCommit']:
        raise ValueError('inconsistent worker release')
    return release['image']


def worker_to_guard(item, app, live):
    if 'airflow-worker-release' in item['images']:
        return item['images']['airflow-worker-release']
    expected = current_worker(app)
    commit = images.image_commit('airflow', expected)
    if live['image'] != expected or live['gitCommit'] != commit:
        raise ValueError('control-only sync would replace the current training release')
    return expected


def validate_live(plan, name, app, *, finished=False):
    if 'gitops_revision' in plan:
        raise ValueError('GitOps candidates cannot use direct sync')
    item = plan['applications'][name]
    if item['action'] not in ('sync', 'guarded'):
        raise ValueError('not eligible for automatic sync')
    spec, status = app['spec'], app['status']
    if (status['sync']['revision'] != plan['commit']
            or status['sync']['status'] not in ('Synced', 'OutOfSync')
            or status.get('operationState', {}).get('phase') in ('Running', 'Terminating')
            or any(c['type'].endswith('Error') for c in status.get('conditions', []))):
        raise ValueError('unexpected dev revision, active operation or comparison error')
    ops = patches(name, item, app)
    if finished:
        if status['sync']['status'] != 'Synced' or status['health']['status'] != 'Healthy':
            raise ValueError('expected Synced / Healthy')
        actual = (spec['source'].get('kustomize') or {}).get('patches', [])
        for entry in item['patches']:
            found = [p for p in actual if p.get('target') == entry['target']]
            if len(found) != 1 or json.loads(found[0]['patch']) != json.loads(entry['patch']):
                raise ValueError('published patch differs from the verified candidate')
    return ops


def unique(entries):
    result = {}
    for key, value in entries:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def validate_checkout(candidate, sha, action):
    if candidate['commit'] != sha:
        import pending_cd
        if action != 'plan' or not pending_cd.receipt_scope.verify_checkout(candidate, sha):
            raise ValueError('candidate and CD checkout differ')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--profile', choices=('spark', 'spark-nov-full', 'operator'), default=os.environ.get('CD_SPARK_PROFILE', 'spark'))
    parser.add_argument('--action', choices=('plan', 'queue', 'patch', 'verify', 'worker'), default='plan')
    parser.add_argument('--app')
    parser.add_argument('--worker-file', type=Path)
    args = parser.parse_args()
    candidate = json.loads(args.candidate.read_bytes(), object_pairs_hook=unique)
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    validate_checkout(candidate, sha, args.action)
    feedback = 'gitops_revision' in candidate or subprocess.check_output(
        ['git', 'ls-tree', '--name-only', sha, '--', 'infra/srcs/kubernetes/feedback/deployment.yaml'], cwd=ROOT)
    plan = preview(build_plan(candidate, feedback=bool(feedback), profile=args.profile,
                              streams=os.environ.get('CD_STREAM_ENABLED') == 'true'))
    if 'gitops_revision' in plan and args.action != 'plan':
        raise ValueError('GitOps candidates cannot use direct sync')
    if args.action == 'plan':
        print(json.dumps(plan, indent=2))
    elif args.action == 'queue':
        print(sha, *(n for n, v in plan['applications'].items() if v['action'] in ('sync', 'guarded')))
    else:
        app = json.load(sys.stdin)
        ops = validate_live(plan, args.app, app, finished=args.action == 'verify')
        if args.action == 'patch':
            encoded = json.dumps(ops, separators=(',', ':'))
            if "'" in encoded:
                raise ValueError('invalid JSON patch')
            print(encoded)
        elif args.action == 'worker' and args.app == 'airflow':
            live = json.loads(args.worker_file.read_bytes(), object_pairs_hook=unique)['data']
            print(worker_to_guard(plan['applications']['airflow'], app, live))


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, OSError, yaml.YAMLError) as exc:
        sys.exit(f'Release refused: {exc}')
