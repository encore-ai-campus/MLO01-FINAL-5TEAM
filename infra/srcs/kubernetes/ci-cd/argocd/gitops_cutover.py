"""Offline cutover planner. Never run kubectl, connect to Argo CD or handle tokens."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys

import yaml

import external_refs
import mlflow_handover
import policy_checks
import redis_handover
import release
import runtime_code
import web_policy
import worker_drain


def repository():
    """Render only a generator. The operator supplies read-token outside both repositories."""
    return {
        'apiVersion': 'kustomize.config.k8s.io/v1beta1', 'kind': 'Kustomization',
        'namespace': 'argocd',
        'generatorOptions': {'disableNameSuffixHash': True,
                             'labels': {'argocd.argoproj.io/secret-type': 'repository'}},
        'secretGenerator': [{
            'name': 'team5-gitops-read',
            'literals': ['type=git', 'project=default', 'url=' + release.GITOPS_URL,
                         'username=x-access-token'],
            'files': ['password=read-token'],
        }],
    }


def registrations():
    release.gitops_preview({'applications': {}})
    return {app['metadata']['name']: app for app in
            yaml.safe_load_all((release.HERE / 'gitops-main.yaml').read_bytes())}


def inventory(snapshot):
    if snapshot.get('kind') not in ('List', 'ApplicationList') or snapshot['metadata'].get('continue'):
        raise ValueError('Expected the complete Application list in argocd')
    apps = {}
    for app in snapshot['items']:
        meta = app['metadata']
        if (app['kind'] != 'Application' or app['apiVersion'] != 'argoproj.io/v1alpha1'
                or meta['namespace'] != 'argocd' or meta['name'] in apps):
            raise ValueError('Invalid or duplicate Application')
        apps[meta['name']] = app
    return apps


def known_source(name, source, expected):
    if source == expected:
        return True
    if name in release.REGISTRATION_ONLY:
        return False
    return source == yaml.safe_load(release.application_file(name).read_bytes())['spec']['source']


def blockers(current, target):
    if current is None:
        return []
    meta, spec, status = current['metadata'], current['spec'], current.get('status', {})
    source, policy = spec.get('source', {}), spec.get('syncPolicy', {})
    expected = target['spec']
    reasons = []
    if (meta.get('ownerReferences') or meta.get('deletionTimestamp') or not meta.get('uid')
            or not meta.get('resourceVersion') or current.get('operation')
            or status.get('operationState', {}).get('phase') in ('Running', 'Terminating')):
        reasons.append('managed-or-busy')
    if (spec.get('project') != expected['project'] or spec.get('destination') != expected['destination']
            or spec.get('sources')):
        reasons.append('ownership')
    if 'automated' in policy and spec != expected:
        reasons.append('automation')
    if (spec.get('ignoreDifferences') or policy.get('syncOptions', []) not in ([], ['FailOnSharedResource=true'])
            or set(policy) - {'automated', 'syncOptions'}):
        reasons.append('custom-policy')
    if not known_source(meta['name'], source, expected['source']):
        reasons.append('overrides-or-unknown-source')
    if (status.get('sync', {}).get('status') != 'Synced' or status.get('health', {}).get('status') != 'Healthy'
            or status.get('conditions')):
        reasons.append('not-clean')
    return reasons


def conflicts(name, apps, target):
    reasons = blockers(apps.get(name), target)
    if name == 'spark-nov-full' and {'spark', 'spark-decision'} & apps.keys():
        reasons.append('spark-ownership')
    return reasons


def transition(action, current, target, patch, revision, reviewed):
    """Move only a reviewed legacy spec to a pinned, manual comparison."""
    name = target['metadata']['name']
    if name not in ('frontend', 'backend', 'feedback-bronze-1216', 'airflow'):
        raise ValueError('Unexpected migration target')
    legacy = yaml.safe_load(release.application_file(name).read_bytes())['spec']['source']
    spec, status = current['spec'], current['status']
    source = dict(spec['source'])
    overrides = source.pop('kustomize', {})
    policy = spec.get('syncPolicy', {})
    allowed = {'frontend': {'images'}, 'backend': {'images', 'patches'},
               'feedback-bronze-1216': {'patches'}, 'airflow': {'patches'}}
    if (source != legacy or not overrides or set(overrides) != allowed[name]
            or set(spec) - {'project', 'source', 'destination', 'syncPolicy', 'ignoreDifferences'}
            or set(blockers(current, target)) & {'ownership', 'managed-or-busy'}
            or status.get('health', {}).get('status') != 'Healthy' or status.get('conditions')
            or status.get('sync', {}).get('status') not in ('Synced', 'OutOfSync')):
        raise ValueError('Unrecognized or unsafe legacy Application')
    if action == 'pause':
        if name != 'backend' or set(policy) != {'automated'} or spec.get('ignoreDifferences'):
            raise ValueError('Only the legacy backend may pause automation')
        return patch + [{'op': 'remove', 'path': '/spec/syncPolicy/automated'}]
    if policy and not (name == 'airflow' and policy == {'syncOptions': ['RespectIgnoreDifferences=true']}):
        raise ValueError('Pause automation and review custom sync options first')
    ignored = spec.get('ignoreDifferences', [])
    if ignored and (name != 'airflow' or any(
            r.get('kind') != 'ConfigMap' or r.get('name') not in ('airflow-config', 'airflow-training')
            or r.get('namespace') != 'default' for r in ignored)):
        raise ValueError('Unknown ignore rules')
    if not re.fullmatch('[0-9a-f]{40}', revision or ''):
        raise ValueError('Full GitOps revision required')
    # Bind the reviewed dev baseline, overrides, resource differences and destination.
    evidence = [current['metadata']['uid'], spec, status['sync'], status.get('resources', []), target, revision]
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    if action == 'review':
        return dict(app=name, revision=revision, review_sha256=digest,
                    overrides=sorted(overrides), ignored_maps=[r['name'] for r in ignored])
    if action != 'reconcile' or reviewed != digest:
        raise ValueError('Review the exact legacy settings and GitOps revision first')
    manual = deepcopy(target['spec'])
    manual['source']['targetRevision'] = revision
    del manual['syncPolicy']['automated']
    return patch + [{'op': 'replace', 'path': '/spec', 'value': manual}]


def manual_registration(action, target, current):
    name = target['metadata']['name']
    release.gitops_source(target, name, registration=True)
    if name in release.REGISTRATION_ONLY and (action != 'stage' or current is not None):
        raise ValueError('Only initial manual registration is supported: ' + name)
    manual = deepcopy(target)
    manual['spec']['syncPolicy'].pop('automated', None)
    return manual


def operation(action, target, apps, repo, revision=None, reviewed=None):
    """Return a create-only Application or a resourceVersion-guarded JSON patch."""
    if (repo.get('repo') != release.GITOPS_URL or repo.get('type') != 'git'
            or repo.get('project') != 'default' or repo.get('insecure')
            or repo.get('connectionState', {}).get('status') != 'Successful'):
        raise ValueError('Verify the private GitOps repository connection in project default')
    name = target['metadata']['name']
    current = apps.get(name)
    manual = manual_registration(action, target, current)
    reasons = conflicts(name, apps, target)
    if action == 'stage' and current is None and not reasons:
        return manual
    if not current:
        raise ValueError(', '.join(reasons) or 'Stage the Application first')
    patch = [{'op': 'test', 'path': '/metadata/' + key, 'value': current['metadata'][key]}
             for key in ('uid', 'resourceVersion')]
    if action in ('pause', 'review', 'reconcile'):
        return transition(action, current, target, patch, revision, reviewed)
    if action == 'stage' and revision and re.fullmatch('[a-f0-9]{40}', revision):
        pinned = deepcopy(manual['spec'])
        pinned['source']['targetRevision'] = revision
        sync = current['status']['sync']
        if (current['spec'] == pinned and not conflicts(name, apps, dict(target, spec=pinned))
                and sync.get('revision') == revision and sync.get('comparedTo', {}).get('source') == pinned['source']):
            return patch + [{'op': 'replace', 'path': '/spec/source/targetRevision', 'value': 'main'}]
    if reasons:
        raise ValueError(name + ': ' + ', '.join(reasons))
    if action == 'stage':
        if current['spec']['source'] == manual['spec']['source']:
            raise ValueError('Already using GitOps main')
        return patch + [{'op': 'add', 'path': '/spec/' + key, 'value': manual['spec'][key]}
                        for key in ('source', 'syncPolicy')]
    sync = current['status']['sync']
    if (action != 'enable' or not re.fullmatch('[a-f0-9]{40}', revision or '')
            or sync.get('revision') != revision or current['spec'] != manual['spec']
            or sync.get('comparedTo', {}).get('source') != manual['spec']['source']):
        raise ValueError('Manual GitOps comparison must match the reviewed main commit')
    return patch + [{'op': 'add', 'path': '/spec/syncPolicy/automated',
                     'value': target['spec']['syncPolicy']['automated']}]


LIVE_APPS = {'frontend': 'django', 'backend': 'fastapi', 'cloudflared': 'cloudflared',
             'airflow': 'scheduler', 'feedback-bronze-1216': 'feedback'}


WORKER_APPS = {'cart-worker', 'conversion-request-worker', 'mlflow', 'live-decision', 'redis-consumer', 'spark-nov-full', 'delta'}
CHECKED_APPS = set(LIVE_APPS) | WORKER_APPS | set(release.TEMPLATES)


def template_issues(name, before, after):
    key = ('ConfigMap', release.TEMPLATES[name])
    field = 'daily-task.yaml' if name == 'airflow-task-release' else 'job.yaml'
    desired = after[key]['data']
    doc = yaml.safe_load(desired[field])
    task = field == 'daily-task.yaml'
    if doc['kind'] != ('Pod' if task else 'Job'):
        raise ValueError('Unexpected template kind')
    pod = doc['spec'] if task else doc['spec']['template']['spec']
    image = desired['image']
    if (not re.fullmatch(r'[^\s]+@sha256:[0-9a-f]{64}', image) or not pod['containers']
            or any(c.get('image') != image for c in pod.get('initContainers', []) + pod['containers'])):
        return [name + '.template-image']
    if task and not daily_task_valid(desired):
        return ['airflow.invalid-daily-task']
    if not task:
        try:
            external_refs.job_template(name, desired)
        except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError):
            return [name + '.template-inputs']
    if key not in before:
        return [name + '.missing-template']
    if before[key]['metadata'].get('deletionTimestamp'):
        return [name + '.deleting-template']
    return [] if before[key].get('data') == desired else [name + '.template-content']


def controller_uid(item, kind):
    refs = [r for r in item['metadata'].get('ownerReferences', []) if r.get('controller')]
    if len(refs) != 1 or refs[0]['kind'] != kind:
        raise ValueError('Expected one controlling owner')
    return refs[0]['uid']


def active_digest(pod, container, owners):
    status = pod['status']
    if controller_uid(pod, 'ReplicaSet') not in owners or not release.pod_ready(pod):
        raise ValueError('Unexpected or unready Pod')
    entry, = [c for c in status['containerStatuses'] if c['name'] == container]
    match = re.fullmatch(r'(?:[^@\s]+@)?(sha256:[a-f0-9]{64})', entry.get('imageID', ''))
    if not entry.get('ready') or not match:
        raise ValueError('Missing ready container digest')
    return match[1]


def runtime_images(name, live, rendered):
    # Separate evidence about running containers from the immutable deployment gate.
    if ((name not in worker_drain.WORKERS and name != 'mlflow') or live.get('kind') != 'List'
            or live.get('metadata', {}).get('continue')):
        raise ValueError('Expected a complete worker or mlflow inventory')
    container = worker_drain.WORKERS.get(name, name)
    items = live['items']
    if any(i['metadata'].get('namespace', 'default') != 'default' for i in items):
        raise ValueError('Unexpected namespace')
    key = ('Deployment', name)
    dep = resources(items)[key]
    target = resources(rendered)[key]
    if dep['metadata'].get('deletionTimestamp'):
        raise ValueError('Deployment is terminating')
    owners = {i['metadata']['uid'] for i in items if i['kind'] == 'ReplicaSet'
              and controller_uid(i, 'Deployment') == dep['metadata']['uid'] and not i['metadata'].get('deletionTimestamp')}
    pods = release.non_evicted_pods(i for i in items if i['kind'] == 'Pod')
    active = [p for p in pods if not p['metadata'].get('deletionTimestamp')]
    count = dep['spec'].get('replicas', 1)
    if not count or len(active) != count or len({p['metadata']['uid'] for p in active}) != count:
        raise ValueError('Incomplete or ambiguous active Pod set')
    refs = []
    for obj in (dep, target):
        entry, = [c for c in obj['spec']['template']['spec']['containers'] if c['name'] == container]
        refs.append(entry.get('image', ''))
    digest = re.fullmatch(r'[^@\s]+@(sha256:[a-f0-9]{64})', refs[1])
    if not digest or not refs[0]:
        raise ValueError('Expected container and pinned GitOps image')
    actual = {active_digest(p, container, owners) for p in active}
    return dict(active=len(active), terminating=len(pods) - len(active), runtime_match=actual == {digest[1]},
                declaration_match=refs[0] == refs[1])


def replica_issues(dep, live, desired, issues):
    count = live['spec'].get('replicas', 1)
    status = live.get('status', {})
    if not count or count != desired['spec'].get('replicas', 1):
        issues.add(dep + '.replicas')
    if (not count or not live['metadata'].get('generation') or any(status.get(k) != count for k in ('readyReplicas', 'availableReplicas', 'updatedReplicas'))
            or status.get('observedGeneration') != live['metadata'].get('generation')
            or live['metadata'].get('deletionTimestamp')):
        issues.add(dep + '.not-ready')


def normalize_volumes(volumes):
    for vol in volumes:
        for kind in ('configMap', 'secret', 'projected'):
            if vol.get(kind, {}).get('defaultMode') == 420:
                del vol[kind]['defaultMode']


def pod_spec_issues(dep, old, new, issues):
    for field in ('volumes', 'serviceAccountName', 'nodeSelector'):
        a, b = [deepcopy(p.get(field)) for p in (old, new)]
        if field == 'volumes':
            normalize_volumes((a or []) + (b or []))
        if a != b:
            issues.add(dep + '.' + field)


def worker_container_issues(dep, x, y, issues):
    label = dep + '.' + y['name']
    if x.get('image') != y['image'] or not re.search(r'@sha256:[a-f0-9]{64}$', y['image']):
        issues.add(label + '.image')
    for field in ('command', 'args', 'env', 'envFrom', 'volumeMounts', 'resources'):
        default = {} if field == 'resources' else []
        if x.get(field, default) != y.get(field, default):
            issues.add(label + '.' + field)


def worker_issues(dep, live, desired, issues):
    for doc in (live, desired):
        try:
            worker_drain.check_spec(doc['spec'])
        except RuntimeError:
            issues.add(dep + '.worker-strategy')
    old, new = [doc['spec']['template']['spec'] for doc in (live, desired)]
    for field in ('affinity', 'automountServiceAccountToken', 'imagePullSecrets'):
        if old.get(field) != new.get(field):
            issues.add(dep + '.' + field)
    if live['spec'].get('selector') != desired['spec'].get('selector'):
        issues.add(dep + '.selector')
    grace = new.get('terminationGracePeriodSeconds', 30)
    if type(grace) is not int or grace < 90:
        issues.add(dep + '.unsafe-grace')
    if old.get('terminationGracePeriodSeconds', 30) != grace:
        issues.add(dep + '.terminationGracePeriodSeconds')


def worker_image(name, rendered, *, legacy=False):
    dep = resources(rendered)['Deployment', name]
    container, = dep['spec']['template']['spec']['containers']
    role = 'web' if name == 'cart-worker' else 'conversion-worker'
    tag = role + '-sha-[0-9a-f]{7}'
    if legacy:
        initial = 'web-v1' if name == 'cart-worker' else 'conversion-worker-258-13c31b88f54f'
        tag = '(?:' + tag + '|' + initial + ')'
    if (container['name'] != worker_drain.WORKERS[name] or not re.fullmatch(
            re.escape(release.images.REPO) + ':' + tag + '@sha256:[a-f0-9]{64}', container['image'])):
        raise ValueError('Expected a pinned worker image for the selected application')
    return container['image']


def worker_ready(name, live, rendered, revision, proof):
    worker_image(name, rendered)
    evidence = runtime_images(name, live, rendered)
    if (evidence['active'] != 1 or evidence['terminating'] or not evidence['runtime_match']
            or not evidence['declaration_match']):
        raise ValueError('Verify the single active worker digest and declaration')
    active, = release.non_evicted_pods(i for i in live['items'] if i['kind'] == 'Pod')
    identity = worker_drain.identity(active, worker_drain.WORKERS[name])
    if (not all(identity.values()) or proof.get('pod') != identity or proof.get('app') != name
            or not revision or proof.get('revision') != revision):
        raise ValueError('Worker evidence does not match the active container and GitOps revision')
    activity = proof.get('activity', {})
    required = set(policy_checks.policy.RULES[name].required) - {'single_worker'}
    if not all(activity.get(key) is True for key in required):
        raise ValueError('Worker drain support or service health not confirmed')


def workload_issues(name, before, after):
    issues = set()
    for dep, required in release.WORKLOADS[name]:
        key = ('Deployment', dep)
        if key not in before or key not in after:
            issues.add(dep + '.missing-deployment')
            continue
        live, desired = before[key], after[key]
        replica_issues(dep, live, desired, issues)
        if dep in worker_drain.WORKERS:
            worker_issues(dep, live, desired, issues)
        old, new = [d['spec']['template']['spec'] for d in (live, desired)]
        pod_spec_issues(dep, old, new, issues)
        for section in ('initContainers', 'containers'):
            a, b = old.get(section, []), new.get(section, [])
            if ([c['name'] for c in a] != [c['name'] for c in b]
                    or (section == 'containers' and not set(required) <= {c['name'] for c in b})):
                issues.add(dep + '.' + section)
                continue
            for x, y in zip(a, b):
                worker_container_issues(dep, x, y, issues)
    return sorted(issues)


def resources(docs):
    index = {}
    for doc in docs:
        if not doc:
            continue
        kind = doc['kind']
        if kind == 'Secret':
            raise ValueError('Never supply Secrets')
        if kind not in ('Deployment', 'ConfigMap'):
            continue
        meta = doc['metadata']
        key = kind, meta['name']
        if key in index or meta.get('namespace', 'default') != 'default':
            raise ValueError('Duplicate or foreign resource')
        index[key] = doc
    return index


def environment(container, maps):
    """Compare declared inputs, including explicit overrides. Never read Secret contents."""
    values, secrets, explicit = {}, [], set()
    for src in container.get('envFrom', []):
        if 'secretRef' in src:
            secrets.append(src)
        else:
            data = maps[src['configMapRef']['name']]
            values.update({src.get('prefix', '') + key: v for key, v in data.items()})
    for entry in container.get('env', []):
        key = entry['name']
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', key) or key in explicit:
            raise ValueError('Invalid or duplicate environment key')
        explicit.add(key)
        ref = entry.get('valueFrom', {}).get('configMapKeyRef')
        values[key] = maps[ref['name']][ref['key']] if ref else entry.get('value', entry.get('valueFrom'))
    return values, secrets


def web_references(container):
    """ConfigMap sources only. Normalize omitted API defaults and preserve import order."""
    imports = [(s.get('prefix', ''), s['configMapRef']['name'], s['configMapRef'].get('optional', False))
               for s in container.get('envFrom', []) if 'configMapRef' in s]
    refs = {}
    for entry in container.get('env', []):
        ref = entry.get('valueFrom', {}).get('configMapKeyRef')
        if ref:
            refs[entry['name']] = (ref['name'], ref['key'], ref.get('optional', False))
    return imports, refs


EXTERNAL_DAGS = {'.airflowignore', 'training-worker-283.yaml',
                 'common_model_retraining_283_1218.py', 'replay_automation_283_1218.py'}


def trial_inputs(pod):
    names = set()
    for volume in pod.get('volumes', []):
        names.add(volume['name'])
        inputs = [volume] + volume.get('projected', {}).get('sources', [])
        names.update(item.get('configMap', {}).get('name') for item in inputs)
    for c in pod.get('containers', []) + pod.get('initContainers', []):
        names.update(m['name'] for m in c.get('volumeMounts', []))
        names.update(src.get('configMapRef', {}).get('name') for src in c.get('envFrom', []))
        for entry in c.get('env', []):
            names.add(entry.get('valueFrom', {}).get('configMapKeyRef', {}).get('name'))
            if entry['name'].startswith(policy_checks.MULTI_NAMESPACE):
                names.add('trial-279-namespaces')
    return {'airflow.' + key for key in names if key and key.startswith('trial-279-')}


TRIAL_DAG = 'trial-279-dag-source'
TRIAL_TEMPLATES = 'trial-279-templates'
TRIAL_FILES = {TRIAL_DAG: ('saved_recommendation_review_trial_279.py', 'trial_dag.py'),
               TRIAL_TEMPLATES: ('apply.yaml', 'register.yaml', 'work.yaml')}


def trial_ref(name):
    return dict(name=name, items=[dict(key=k, path=k) for k in TRIAL_FILES[name]])


def trial_scheduler(pod):
    scheduler, = [c for c in pod['containers'] if c['name'] == 'scheduler']
    flags = [e for e in scheduler.get('env', []) if e['name'].startswith(policy_checks.MULTI_NAMESPACE)]
    expected = [dict(name=k, value=v) for k, v in zip(policy_checks.TRIAL_KEYS, ('True', 'default,ml-trial-279'))]
    path = '/opt/ml279/templates'
    mounts = [m for m in scheduler.get('volumeMounts', [])
              if m['name'] == TRIAL_TEMPLATES or m['mountPath'] == path]
    if flags != expected or mounts != [dict(name=TRIAL_TEMPLATES, mountPath=path, readOnly=True)]:
        return False
    for entry in flags:
        scheduler['env'].remove(entry)
    scheduler['volumeMounts'].remove(mounts[0])
    return True


def legacy_trial_projection(volume, template, current):
    # Only the two whole-volume sources observed before the manual cutover.
    projection = dict(volume.get('projected', {}))
    sources = [dict(configMap=dict(name=k)) for k in ('airflow-dag', TRIAL_DAG)]
    return (set(volume) == {'name', 'projected'} and projection.pop('defaultMode', 420) == 420
            and projection == dict(sources=sources)
            and template == dict(name=TRIAL_TEMPLATES, configMap=dict(name=TRIAL_TEMPLATES))
            and all(set(current.get(name, {})) == set(files) for name, files in TRIAL_FILES.items()))


def trial_control(pod, current=None):
    # Strip only the exact reviewed trial bindings on a copy, then run the original checks.
    clean = deepcopy(pod)
    volume, = [v for v in clean['volumes'] if v['name'] == TRIAL_TEMPLATES]
    ref = volume['configMap']
    if ref.pop('defaultMode', 420) != 420:
        raise ValueError('Unexpected trial template permissions')
    clean['volumes'].remove(volume)
    dags = dag_volume(clean)
    if current is not None and legacy_trial_projection(dags, volume, current):
        del dags['projected']
        dags['configMap'] = dict(name='airflow-dag')
    else:
        if ref != trial_ref(TRIAL_TEMPLATES):
            raise ValueError('Unexpected trial template projection')
        dags['projected']['sources'].remove(dict(configMap=trial_ref(TRIAL_DAG)))
    if not trial_scheduler(clean) or trial_inputs(clean):
        raise ValueError('Unexpected trial bindings')
    return clean


def control_pair(old, new, current):
    issues = trial_inputs(old) | trial_inputs(new)
    if not issues:
        if set(TRIAL_FILES).intersection(current):
            issues.add('airflow.trial-279-unmounted')
        return old, new, issues
    try:
        before, after = trial_control(old, current), trial_control(new)
    except (KeyError, ValueError, TypeError):
        return old, new, issues
    missing = {'airflow.missing.' + k for name, keys in TRIAL_FILES.items()
               for k in keys if not current.get(name, {}).get(k, '').strip()}
    return before, after, missing


def dag_mount(container):
    mounts = [m for m in container.get('volumeMounts', [])
              if m['name'] == 'dags' or m.get('mountPath') == '/opt/team-dags']
    if len(mounts) != 1:
        return False
    m = mounts[0]
    return (m['name'] == 'dags' and m.get('mountPath') == '/opt/team-dags'
            and 'subPath' not in m and 'subPathExpr' not in m)


def dag_volume(pod):
    consumers = [c for c in pod['containers'] if c['name'] in ('api', 'scheduler', 'dag-processor', 'base')]
    if not consumers or not all(dag_mount(c) for c in consumers):
        return {}
    volumes = [v for v in pod.get('volumes', []) if v['name'] == 'dags']
    return volumes[0] if len(volumes) == 1 else {}


def original_dags(pod):
    volume = dag_volume(pod)
    ref = volume.get('configMap', {})
    return (set(volume) == {'name', 'configMap'} and set(ref) <= {'name', 'defaultMode', 'optional'}
            and ref.get('name') == 'airflow-dag' and ref.get('defaultMode', 420) == 420
            and ref.get('optional', False) is False)


def projected_dags(pod, expected):
    volume = dag_volume(pod)
    if set(volume) != {'name', 'projected'}:
        return False
    sources = volume['projected'].get('sources', [])
    remaining = dict(expected)
    for source in sources:
        ref = source.get('configMap', {})
        keys = remaining.pop(ref.get('name'), None)
        if not keys or ref.get('optional') or set(source) != {'configMap'}:
            return False
        files = [(item['key'], item['path']) for item in ref.get('items', [])]
        if sorted(files) != sorted((key, key) for key in keys):
            return False
    return not remaining


def airflow_env(container, sources):
    imports, _ = web_references(container)
    return (imports == [('', name, False) for name in sources]
            and not set(policy_checks.RUNTIME + policy_checks.EXECUTOR_KEYS + (policy_checks.OUTPUT,)).intersection(
                item['name'] for item in container.get('env', [])))


def executor_route(pod, control):
    directory = '/opt/airflow/executor'
    scheduler, = [c for c in pod['containers'] if c['name'] == 'scheduler']
    mounts = [m for m in scheduler.get('volumeMounts', []) if m['name'] == 'executor']
    volumes = [v for v in pod.get('volumes', []) if v['name'] == 'executor']
    if len(volumes) != 1 or mounts != [dict(name='executor', mountPath=directory, readOnly=True)]:
        return False
    files = volumes[0].get('projected', {}).get('sources', [])
    routes = {'airflow-executor': 'pod_template_file.yaml', 'airflow-task-release': 'daily-task.yaml'}
    for source in files:
        ref = source.get('configMap', {})
        key = routes.pop(ref.get('name'), None)
        if (not key or set(source) != {'configMap'} or ref.get('items') != [dict(key=key, path=key)]
                or (key == 'pod_template_file.yaml' and ref.get('optional'))):
            return False
    overrides = {e['name'] for e in scheduler.get('env', [])}
    return (not routes and not overrides.intersection(policy_checks.EXECUTOR_KEYS)
            and control.get('AIRFLOW__CORE__EXECUTOR') == 'KubernetesExecutor'
            and control.get('AIRFLOW__KUBERNETES_EXECUTOR__POD_TEMPLATE_FILE') == directory + '/pod_template_file.yaml')


def daily_task_valid(data):
    task = yaml.safe_load(data.get('daily-task.yaml', '')) or {}
    containers = task.get('spec', {}).get('containers', [])
    if task.get('kind') != 'Pod' or len(containers) != 1 or trial_inputs(task['spec']):
        return False
    base, = containers
    image = data.get('image', '')
    keys = [e for e in base.get('env', []) if e['name'] in policy_checks.REPLAY_FIELDS]
    expected = [dict(name=k, valueFrom=dict(configMapKeyRef=dict(name='airflow-training', key=k)))
                for k in policy_checks.REPLAY_FIELDS]
    return (base.get('name') == 'base' and base.get('image') == image
            and re.fullmatch(re.escape(release.images.REPO) + r':airflow-task-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}', image)
            and not base.get('envFrom') and len(keys) == len(expected) and all(e in keys for e in expected))


def worker_valid(template, worker):
    containers = template['spec']['containers']
    if template.get('kind') != 'Pod' or not containers or containers[0]['name'] != 'base':
        return False
    base = containers[0]
    commits = [item for item in base.get('env', []) if item['name'] == policy_checks.COMMIT]
    return (airflow_env(base, ('airflow-config', 'airflow-training'))
            and base.get('image') == worker['image']
            and commits == [dict(name=policy_checks.COMMIT, value=worker['gitCommit'])])


def executor_issues(current, desired, expected):
    target = desired['airflow-executor']
    template = yaml.safe_load(target['pod_template_file.yaml'])
    executor = template['spec']
    issues = trial_inputs(executor)
    if not projected_dags(executor, expected):
        issues.add('airflow.invalid-executor-target')
    if not worker_valid(template, desired['airflow-worker-release']):
        issues.add('airflow.invalid-worker')
    previous = current.get('airflow-executor', {})
    if set(previous) != {'pod_template_file.yaml'} or set(previous) != set(target):
        return issues | {'airflow.executor-content'}
    old = yaml.safe_load(previous['pod_template_file.yaml'])
    issues.update(trial_inputs(old['spec']))
    # The only allowed migration is the original whole DAG volume to the reviewed projection.
    volumes = [v for v in old['spec'].get('volumes', []) if v['name'] == 'dags']
    if volumes == [dict(name='dags', configMap=dict(name='airflow-dag'))] and 'airflow.invalid-executor-target' not in issues:
        projected = next(v for v in executor['volumes'] if v['name'] == 'dags')
        old['spec']['volumes'] = [projected if v is volumes[0] else v for v in old['spec']['volumes']]
        issues.add('airflow.projection.airflow-executor')
    if old != template:
        issues.add('airflow.executor-content')
    return issues


def control_issues(pod, maps):
    issues = set()
    sources = ('airflow-config', 'airflow-control-config', 'airflow-training')
    for c in pod.get('initContainers', []) + pod['containers']:
        if c['name'] in ('api', 'scheduler', 'dag-processor', 'migrate') and not airflow_env(c, sources):
            issues.add('airflow.runtime-override')
    if any(key.startswith(policy_checks.MULTI_NAMESPACE) for name in sources for key in maps.get(name, {})):
        issues.add('airflow.trial-279-namespaces')
    if not executor_route(pod, maps.get('airflow-control-config', {})):
        issues.add('airflow.executor-route')
    return issues


def airflow_issues(old, new, current, desired):
    sys.path.insert(0, str(release.HERE.parent / 'dispatcher'))
    try:
        import dag_bundle
    finally:
        sys.path.pop(0)
    code = dag_bundle.bundle(release.K8S / 'airflow/dags')
    expected = {'airflow-dag': EXTERNAL_DAGS, 'airflow-managed-dags': set(code)}
    old, new, issues = control_pair(old, new, current)
    if desired['airflow-managed-dags'] != {key: data.decode() for key, data in code.items()}:
        issues.add('airflow.source-drift')
    if not projected_dags(new, expected):
        issues.add('airflow.invalid-scheduler-target')
    issues.update(control_issues(old, current))
    issues.update(control_issues(new, desired))
    issues.update(executor_issues(current, desired, expected))
    issues.update(airflow_runtime(current, desired))
    issues.update(airflow_content(old, current, desired, code, expected))
    return issues


def training_issues(current):
    issues = set()
    training = current['airflow-training']
    for key in policy_checks.REPLAY_FIELDS:
        if not training.get(key, '').strip():
            issues.add('airflow.missing.' + key)
    if not policy_checks.runtime_valid(training):
        issues.add('airflow.invalid-training')
    if 'airflow-task-release' not in current:
        issues.add('airflow.missing.airflow-task-release')
    elif not daily_task_valid(current['airflow-task-release']):
        issues.add('airflow.invalid-daily-task')
    return issues


def airflow_runtime(current, desired):
    issues = training_issues(current)
    worker = desired['airflow-worker-release']
    commit = release.images.image_commit('airflow', worker['image'])
    if commit != worker.get('gitCommit') or current.get('airflow-worker-release') != worker:
        issues.add('airflow.worker-release')
    for maps in (current, desired):
        config = maps['airflow-config']
        if config.get(policy_checks.OUTPUT) != '/opt/airflow/shared/retraining':
            issues.add('airflow.output-root')
        if config.get(policy_checks.COMMIT) != commit:
            issues.add('airflow.worker-release')
        control = maps.get('airflow-control-config', {})
        if (set(policy_checks.RUNTIME).intersection(config.keys() | control.keys())
                or {policy_checks.OUTPUT, policy_checks.COMMIT}.intersection(control)):
            issues.add('airflow.runtime-override')
    for key in EXTERNAL_DAGS:
        if not current['airflow-dag'].get(key, '').strip():
            issues.add('airflow.missing.' + key)
    return issues


def airflow_content(old, current, desired, code, expected):
    issues = set()
    active = current.get('airflow-managed-dags', {})
    if original_dags(old):
        issues.add('airflow.projection.dags')
        active = current['airflow-dag']
    elif not projected_dags(old, expected):
        issues.add('airflow.invalid-scheduler-source')
    for filename in code:
        if not active.get(filename) or active[filename] != desired['airflow-managed-dags'].get(filename):
            issues.add('airflow.dag-content.' + filename)
    if current.get('airflow-managed-dags') != desired['airflow-managed-dags']:
        issues.add('airflow.projection.airflow-managed-dags')
    return issues


def reference_issues(key, a, b, issues):
    old_imports, old_refs = web_references(a)
    new_imports, new_refs = web_references(b)
    if old_imports != new_imports:
        issues.add(key + '.configMapRef')
    for field in old_refs.keys() | new_refs.keys():
        if old_refs.get(field) != new_refs.get(field):
            issues.add(key + '.configMapKeyRef.' + field)


def compare_env_fields(key, x, y, issues):
    for field in x.keys() | y.keys():
        if field not in x or field not in y or x[field] != y[field]:
            issues.add(key + '.env.' + field)


def container_issues(name, key, containers, maps, check_refs):
    a, b = containers
    current, desired = maps
    issues = set()
    if a['image'] != b['image'] or not re.search(r'@sha256:[a-f0-9]{64}$', b['image']):
        issues.add(key + '.image')
    x, secrets = environment(a, current)
    y, expected = environment(b, desired)
    if check_refs and name in ('frontend', 'backend'):
        reference_issues(key, a, b, issues)
    if secrets != expected:
        issues.add(key + '.secret-references')
    compare_env_fields(key, x, y, issues)
    if key == 'fastapi' and not y.get('REC_FALLBACK_LIVE_RUN_ID'):
        issues.add('fastapi.fallback-run-id')
    if (name, key) in (('frontend', 'django'), ('backend', 'fastapi')):
        issues.update(key + '.' + error for error in web_policy.mode_errors(name, y))
    if name == 'feedback-bronze-1216':
        for field in ('command', 'args', 'volumeMounts'):
            if a.get(field) != b.get(field):
                issues.add(key + '.' + field)
    return issues


def compare(name, live, rendered, *, check_refs=False):
    """Report keys only. No writes, cluster calls or raw configuration in the output."""
    if name not in CHECKED_APPS or live['kind'] != 'List' or live.get('metadata', {}).get('continue'):
        raise ValueError('Expected one complete live resource list')
    rendered = list(rendered)
    before, after = resources(live['items']), resources(rendered)
    if name in release.TEMPLATES:
        return template_issues(name, before, after)
    if name in WORKER_APPS:
        issues = workload_issues(name, before, after)
        if name == 'mlflow':
            issues.extend(mlflow_handover.issues(live['items'], rendered))
        return sorted(issues)
    maps = [{k: v.get('data', {}) for (kind, k), v in group.items() if kind == 'ConfigMap'}
            for group in (before, after)]
    current, desired = maps
    if name == 'airflow':
        if any(key.startswith('trial-279-') for key in desired):
            raise ValueError('External trial settings must remain unmanaged')
        if 'airflow-task-release' in desired:
            raise ValueError('Daily template must remain in its own Application')
        for external in ('airflow-training', 'airflow-dag'):
            if external in desired:
                raise ValueError('External Airflow settings must remain unmanaged')
            current.setdefault(external, {})
            desired[external] = current[external]
    old, new = [group['Deployment', name]['spec']['template']['spec'] for group in (before, after)]
    issues = set()
    claims = [{v['name']: v['persistentVolumeClaim'] for v in pod.get('volumes', [])
               if 'persistentVolumeClaim' in v} for pod in (old, new)]
    if claims[0] != claims[1]:
        issues.add('persistent-volume')
    for section in ('initContainers', 'containers'):
        left, right = [{c['name']: c for c in pod.get(section, [])} for pod in (old, new)]
        if len(left) != len(old.get(section, [])) or len(right) != len(new.get(section, [])):
            raise ValueError('Duplicate container')
        if left.keys() != right.keys() or (section == 'containers' and LIVE_APPS[name] not in right):
            issues.add('container-set')
        for key in left.keys() & right.keys():
            issues.update(container_issues(name, key, (left[key], right[key]), maps, check_refs))
    if name == 'airflow':
        issues.update(airflow_issues(old, new, current, desired))
    return sorted(issues)


def diagnose_images(args, parser):
    if not args.live or not args.rendered:
        parser.error('Supply --app, --live and --rendered for image diagnosis')
    result = runtime_images(args.app, json.loads(args.live.read_bytes()), yaml.safe_load_all(args.rendered.read_bytes()))
    print(json.dumps(result, sort_keys=True))
    if not result['runtime_match'] or not result['declaration_match']:
        raise ValueError('Review runtime image or deployment declaration')
    return


def job_evidence(args, live, rendered):
    if not args.job_evidence or not args.run_id:
        raise ValueError('Job comparison requires --job-evidence and --run-id')
    if len(rendered) != 1 or rendered[0].get('apiVersion') != 'v1':
        raise ValueError('Expected one Job template ConfigMap only')
    proof = json.loads(args.job_evidence.read_bytes(), object_pairs_hook=release.unique)
    index = resources(live['items'])
    maps = {n: doc.get('data', {}) for (kind, n), doc in index.items()
            if kind == 'ConfigMap' and not doc['metadata'].get('deletionTimestamp')}
    consumer = index.get(('Deployment', 'redis-consumer'))
    if args.app == 'replay' and consumer is None:
        raise ValueError('Missing replay consumer')
    external_refs.job_snapshot({args.app: rendered}, maps, proof, args.run_id, consumer)


def check_runtime_inputs(args, live, rendered):
    if not args.runtime_hashes:
        raise ValueError('External code comparison requires --runtime-hashes')
    modes = set()
    for docs in (live['items'], rendered):
        index = resources(docs)
        for dep in runtime_code.targets([args.app]):
            pod = index['Deployment', dep]['spec']['template']['spec']
            if dep == runtime_code.REDIS:
                modes.add(runtime_code.redis_mode(pod))
            else:
                runtime_code.check_mount(dep, pod)
    if len(modes) > 1:
        raise ValueError('Redis source mode changed')
    hashes = json.loads(args.runtime_hashes.read_bytes(), object_pairs_hook=release.unique)
    runtime_code.verify([args.app], hashes, redis=next(iter(modes), None))


def require_match(args, parser):
    if args.app not in CHECKED_APPS or not args.live or not args.rendered:
        parser.error('Supply --app, --live and --rendered for the cutover comparison')
    live = json.loads(args.live.read_bytes(), object_pairs_hook=release.unique)
    rendered = [doc for doc in yaml.safe_load_all(args.rendered.read_bytes()) if doc]
    issues = compare(args.app, live, rendered, check_refs=args.check_refs or args.action == 'enable')
    activation_pin = None
    if not issues and args.action == 'enable' and args.app == 'live-decision':
        import live_guard
        if not args.worker_evidence:
            raise ValueError('Supply live Kafka journal evidence')
        proof = json.loads(args.worker_evidence.read_bytes(), object_pairs_hook=release.unique)
        live_guard.activation(live['items'], proof, args.revision)
        writer, = rendered
        activation_pin = live_guard.active_contract(writer)
    if not issues and args.action == 'enable' and args.app in worker_drain.WORKERS:
        if not args.worker_evidence:
            raise ValueError('Supply --worker-evidence for worker activation')
        proof = json.loads(args.worker_evidence.read_bytes(), object_pairs_hook=release.unique)
        worker_ready(args.app, live, rendered, args.revision, proof)
    if not issues and args.app in runtime_code.APPS:
        check_runtime_inputs(args, live, rendered)
    if not issues and args.app in external_refs.JOBS:
        job_evidence(args, live, rendered)
    # Only the pinned manual comparison may precede the reviewed DAG volume migration.
    projections = {'airflow.projection.dags', 'airflow.projection.airflow-managed-dags',
                   'airflow.projection.airflow-executor'}
    blocked = [key for key in issues if not (args.action == 'reconcile' and key in projections)]
    if blocked:
        raise ValueError('Review runtime differences: ' + ', '.join(blocked))
    return activation_pin


def audit_targets(targets, apps):
    for name, target in targets.items():
        state = 'missing' if name not in apps else 'manual-review'
        if name in apps and apps[name]['spec'] == target['spec']:
            state = 'gitops-configured'
        print(name, ','.join(conflicts(name, apps, target)) or state)
    return


def inspect_mlflow(args, parser):
    if args.app != 'mlflow' or not args.live or not args.rendered:
        parser.error('Supply --app mlflow, --live, --rendered and --revision')
    live = json.loads(args.live.read_bytes(), object_pairs_hook=release.unique)
    rendered = [doc for doc in yaml.safe_load_all(args.rendered.read_bytes()) if doc]
    differences = compare('mlflow', live, rendered)
    runtime = runtime_images('mlflow', live, rendered)
    return mlflow_handover.snapshot(live, rendered, args.revision, differences, runtime)


def mlflow_proof(args):
    if not args.mlflow_evidence:
        raise ValueError('Supply --mlflow-evidence for MLflow cutover')
    return json.loads(args.mlflow_evidence.read_bytes(), object_pairs_hook=release.unique)


def manual_app(app, revision, name):
    target = registrations()[name]
    manual = deepcopy(target['spec'])
    del manual['syncPolicy']['automated']
    status = app['status']
    sync = status['sync']
    if (app['spec'] != manual or sync.get('revision') != revision
            or sync.get('comparedTo', {}).get('source') != manual['source']
            or sync.get('status') not in ('Synced', 'OutOfSync')
            or status.get('health', {}).get('status') != 'Healthy' or status.get('conditions')
            or set(blockers(app, target)) - {'not-clean'}
            or status.get('operationState', {}).get('phase') not in (None, 'Succeeded')):
        raise ValueError('Review the manual Application and exact main revision')


def review_mlflow(args, parser):
    current = inspect_mlflow(args, parser)
    if args.action == 'mlflow-preflight':
        apps = inventory(json.load(sys.stdin, object_pairs_hook=release.unique))
        manual_app(apps['mlflow'], current['revision'], 'mlflow')
        mlflow_handover.proof_for(current, mlflow_proof(args)['before'])
        print('MLflow offline checks passed; no sync requested')
        return
    print(json.dumps(current, sort_keys=True))


def redis_snapshot(args, parser):
    if args.app != 'redis-consumer' or not all((args.live, args.rendered, args.redis_inputs)):
        parser.error('Supply --app redis-consumer, --live, --rendered, --redis-inputs and --revision')
    live = json.loads(args.live.read_bytes(), object_pairs_hook=release.unique)
    rendered = [doc for doc in yaml.safe_load_all(args.rendered.read_bytes()) if doc]
    issues = compare(args.app, live, rendered)
    if issues:
        raise ValueError('Review Redis baseline differences: ' + ', '.join(issues))
    inputs = json.loads(args.redis_inputs.read_bytes(), object_pairs_hook=release.unique)
    return redis_handover.snapshot(live['items'], rendered, inputs, args.revision)


def review_redis(args, parser):
    current = redis_snapshot(args, parser)
    if args.action == 'redis-baseline':
        print(json.dumps(current, sort_keys=True))
        return
    if not all((args.redis_jobs, args.redis_lock, args.redis_evidence)):
        parser.error('Supply --redis-jobs, --redis-lock, --redis-evidence')
    jobs, lock, proof = [json.loads(p.read_bytes(), object_pairs_hook=release.unique)
                         for p in (args.redis_jobs, args.redis_lock, args.redis_evidence)]
    if (lock['kind'] != 'ConfigMap' or lock['metadata']['name'] != redis_handover.release_lock.NAME
            or lock['metadata']['namespace'] != 'default' or lock['metadata'].get('deletionTimestamp')):
        raise ValueError('Invalid Redis release lock')
    apps = inventory(json.load(sys.stdin, object_pairs_hook=release.unique))
    app = apps[args.app]
    manual_app(app, args.revision, args.app)
    if proof['before']['application_uid'] != app['metadata']['uid']:
        raise ValueError('Unexpected Redis Application identity')
    guard = (json.loads(args.redis_resume_guard.read_bytes(), object_pairs_hook=release.unique)
             if args.redis_resume_guard else None)
    redis_handover.preflight(current, proof['before'], jobs, lock, guard)
    if args.action == 'redis-preflight':
        print('Redis offline checks passed. No sync requested.')
        return
    if not args.repo:
        parser.error('Supply the GitOps --repo status')
    redis_handover.activation(current, proof, app)
    result = operation('enable', registrations()[args.app], apps, json.loads(args.repo.read_bytes()),
                       args.revision, args.reviewed)
    print(json.dumps(result, indent=2))


def plan_operation(args, parser):
    targets = registrations()
    activating = args.app == 'mlflow' and args.action == 'enable'
    activation_pin = None
    if args.action in ('compare', 'reconcile', 'enable') and not activating:
        activation_pin = require_match(args, parser)
        if args.action == 'compare':
            print(args.app, 'matched checked settings')
            return
    current = inspect_mlflow(args, parser) if activating else None
    apps = inventory(json.load(sys.stdin, object_pairs_hook=release.unique))
    if args.action == 'audit':
        return audit_targets(targets, apps)
    if args.app not in targets or not args.repo:
        parser.error('Specify one registered --app and its --repo status file')
    if activating:
        mlflow_handover.activation(current, mlflow_proof(args), apps['mlflow'])
    result = operation(args.action, targets[args.app], apps, json.loads(args.repo.read_bytes()),
                       args.revision, args.reviewed)
    if activation_pin:
        print('CI_LIVE_ACTIVATION_SHA256=' + activation_pin, file=sys.stderr)
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('repository', 'audit', 'compare', 'runtime-images',
                                           'mlflow-baseline', 'mlflow-preflight', 'redis-baseline',
                                           'redis-preflight', 'pause', 'review', 'reconcile', 'stage', 'enable'))
    parser.add_argument('--app')
    parser.add_argument('--runtime-hashes', type=Path, help='Runtime ConfigMap fingerprints for the selected app')
    parser.add_argument('--live', type=Path, help='Deployment and referenced ConfigMaps as a Kubernetes List')
    parser.add_argument('--rendered', type=Path, help='Kustomize output from the reviewed GitOps commit')
    parser.add_argument('--redis-inputs', type=Path, help='Fingerprint output of redis_handover.py')
    parser.add_argument('--redis-jobs', type=Path, help='Complete default Job inventory')
    parser.add_argument('--redis-resume-guard', type=Path, help='Current Job policies, bindings and Pods')
    parser.add_argument('--redis-lock', type=Path, help='Current scoped release lock')
    parser.add_argument('--redis-evidence', type=Path, help='Redis runtime and partition evidence')
    parser.add_argument('--mlflow-evidence', type=Path, help='MLflow readback and recovery evidence')
    parser.add_argument('--worker-evidence', type=Path, help='Worker identity and activity for activation')
    parser.add_argument('--job-evidence', type=Path, help='Local external dependency evidence JSON, key names only')
    parser.add_argument('--run-id', help='Approved replay ID for Job templates')
    parser.add_argument('--repo', type=Path, help='Argo CD repository status JSON, no credentials')
    parser.add_argument('--revision', help='Reviewed full GitOps main SHA')
    parser.add_argument('--reviewed', help='Fingerprint of independently reviewed settings')
    parser.add_argument('--check-refs', action='store_true', help='Also compare web ConfigMap references')
    args = parser.parse_args()
    if args.check_refs and (args.action != 'compare' or args.app not in ('frontend', 'backend')):
        parser.error('--check-refs is only for frontend or backend compare')
    if args.action == 'runtime-images':
        return diagnose_images(args, parser)
    if args.action == 'repository':
        print(yaml.safe_dump(repository(), sort_keys=False), end='')
        return
    if args.action in ('mlflow-baseline', 'mlflow-preflight'):
        return review_mlflow(args, parser)
    if args.action in ('redis-baseline', 'redis-preflight') or (args.action == 'enable' and args.app == 'redis-consumer'):
        return review_redis(args, parser)
    return plan_operation(args, parser)


if __name__ == '__main__':
    try:
        main()
    except (OSError, KeyError, TypeError, IndexError, AttributeError, json.JSONDecodeError, yaml.YAMLError):
        sys.exit('Invalid cutover input')
    except ValueError as error:
        sys.exit(str(error))
