"""Recreate only missing, versioned ConfigMaps from this application's deployment history."""
from contextvars import ContextVar
import base64
import hashlib
import json
import os
import re

import yaml

import configmap_guard as guard
import deployment_policy
import policy_checks
import release
import release_lock


WEB = ('frontend', 'backend', 'cloudflared')
RESTRICTED = ContextVar('restricted_recovery', default=False)


# External runtime maps and mutable names have no reliable historical identity.
GENERATORS = {
    'frontend': ('frontend-runtime', 'frontend-envoy'),
    'backend': ('backend-runtime',),
    'cloudflared': ('cloudflared-envoy',),
    'redis-consumer': ('redis-saved-restart', 'redis-db0-recovery-tool'),
}


def eligible(app, name):
    return (any(re.fullmatch(prefix + '-[a-z0-9]{10}', name) for prefix in GENERATORS[app])
            or (app == 'backend' and bool(re.fullmatch('rec-ranking-selection-[0-9a-f]{12}', name))))


def targets(cd, app):
    """Use the same required/idle distinction as the normal rollout guard."""
    requests = {}
    for deployment, _ in release.WORKLOADS.get(app, [(app, [])]):
        live = cd.get('deployment', deployment)
        if live['metadata']['name'] != deployment or live['metadata'].get('deletionTimestamp'):
            raise RuntimeError('unexpected recovery workload')
        labels = live['spec']['selector']['matchLabels']
        selector = ','.join(k + '=' + v for k, v in labels.items())
        if not selector:
            raise RuntimeError('missing recovery selector')
        pods = cd.get('pods', '-l', selector)['items']
        active, history, _, _, _ = guard.inventory(cd, live, selector, pods)
        for name in active.keys() | history.keys():
            if eligible(app, name):
                req = requests.setdefault(name, dict(required=False, keys=set(), owners={}))
                req['owners'][deployment] = live['metadata']['uid']
                req['required'] |= name in active
                req['keys'].update(active.get(name, set()) | history.get(name, set()))
    return requests


def missing(cd, app):
    requests = targets(cd, app)
    present = guard.lookup(cd, requests, reject_deleting=True)
    return {name: req for name, req in requests.items() if name not in present}


def source_ok(source, expected):
    # Legacy Argo image overrides may change the Deployment, never the generated data.
    options = source.get('kustomize') or {}
    return ({k: v for k, v in source.items() if k != 'kustomize'} == expected
            and set(options) <= {'images', 'patches'}
            and all(p.get('target', {}).get('kind') == 'Deployment'
                    for p in options.get('patches', [])))


def history(cd, app, plan, gitops):
    obj = json.loads(cd.remote('argocd', 'app', 'get', app, '--refresh', '-o', 'json'))
    meta, spec, status = obj['metadata'], obj['spec'], obj['status']
    if gitops:
        reference, = [d for d in yaml.safe_load_all((release.HERE / 'gitops-main.yaml').read_bytes())
                      if d['metadata']['name'] == app]
    else:
        reference = yaml.safe_load(release.application_file(app).read_bytes())
    expected = reference['spec']['source']
    policy = spec.get('syncPolicy', {})
    auto = policy.get('automated')
    safe = (isinstance(auto, dict) and auto.get('enabled') is not False and not auto.get('prune')
            and not auto.get('selfHeal') and 'FailOnSharedResource=true' in policy.get('syncOptions', []))
    trusted = (safe and spec['source'] == expected) if gitops else auto is None
    if (meta['name'] != app or meta['namespace'] != 'argocd' or meta.get('deletionTimestamp')
            or obj.get('operation') or spec.get('sources') or spec['project'] != 'default'
            or spec['destination'] != reference['spec']['destination']
            or not source_ok(spec['source'], expected)
            or not trusted
            or status['sync']['revision'] != plan['gitops_revision' if gitops else 'commit']
            or status['sync']['status'] not in ('Synced', 'OutOfSync')
            or status.get('operationState', {}).get('phase') in ('Running', 'Terminating')
            or any(c['type'].endswith('Error') for c in status.get('conditions', []))):
        raise RuntimeError('unsafe ConfigMap recovery source: ' + app)
    revisions = []
    for row in reversed(status.get('history', [])):
        rev = row.get('revision', '')
        if (re.fullmatch('[0-9a-f]{40}', rev) and rev not in revisions
                and source_ok(row.get('source', {}), expected)):
            revisions.append(rev)
    return meta['uid'], spec['source'], revisions


def candidate(docs, name, request):
    matches = [d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == name]
    if not matches:
        return None
    cm, = matches
    if cm['apiVersion'] != 'v1' or cm['metadata'].get('deletionTimestamp'):
        raise ValueError('invalid historical ConfigMap')
    referenced = set()
    for doc in docs:
        if doc['kind'] == 'Deployment' and doc['metadata']['name'] in request['owners']:
            required = {}
            guard.collect(doc['spec']['template']['spec'], required, {})
            referenced.update(required)
    if name not in referenced:
        return None
    keys, _ = guard.fingerprint(cm)
    if not keys or not request['keys'] <= keys:
        raise ValueError('historical ConfigMap lacks required keys')
    if name.startswith('rec-ranking-selection-'):
        raw = base64.b64decode(cm['binaryData']['serving-selection.json'], validate=True)
        if not hashlib.sha256(raw).hexdigest().startswith(name.rsplit('-', 1)[-1]):
            raise ValueError('selection file hash mismatch')
    # Never replay owner references, hooks, finalizers or last-applied annotations.
    result = {key: cm[key] for key in ('apiVersion', 'kind', 'data', 'binaryData', 'immutable') if key in cm}
    result['metadata'] = dict(name=name, namespace='default', annotations={
        'argocd.argoproj.io/sync-options': 'Prune=false',
        'argocd.argoproj.io/compare-options': 'IgnoreExtraneous'})
    return result


def resolve(cd, app, requests, revisions):
    originals = {}
    for rev in revisions:
        raw = cd.remote('argocd', 'app', 'manifests', app, '--revision', rev)
        docs = [d for d in yaml.safe_load_all(raw) if d and d['metadata'].get('namespace', 'default') == 'default']
        for name in sorted(requests.keys() - originals.keys()):
            obj = candidate(docs, name, requests[name])
            if obj:
                originals[name] = (rev, obj)
        if len(originals) == len(requests):
            break
    for name in sorted(requests.keys() - originals.keys()):
        cd.audit(app, 'configmap-no-source', configmap=name, required=requests[name]['required'])
        if requests[name]['required']:
            raise RuntimeError('missing verified ConfigMap source: ' + name)
    return originals


def restore(cd, app, revision, obj, *, plan, owner, gitops):
    name = obj['metadata']['name']
    expected = guard.fingerprint(obj)
    existing = guard.lookup(cd, [name], reject_deleting=True)
    if name in existing:
        if existing[name] != expected:
            raise RuntimeError('concurrent ConfigMap conflict: ' + name)
        cd.audit(app, 'configmap-already-present', configmap=name, revision=revision)
        return
    cd.audit(app, 'configmap-create', configmap=name, revision=revision, sha256=expected[1])
    # Create-only. A competing create or uncertain response stops this attempt.
    if app in WEB:
        base = plan['gitops_revision' if gitops else 'commit']
        receipt = cd.remote('team5-configmap-recover', app, 'main' if gitops else 'dev',
                            base, revision, owner, name, expected[1])
        if receipt.strip() != 'restored ' + name:
            raise RuntimeError('ConfigMap recovery receipt mismatch')
    else:
        cd.kube('create', '-f', '-', '-o', 'name', body=json.dumps(obj))
    if guard.lookup(cd, [name], reject_deleting=True).get(name) != expected:
        raise RuntimeError('ConfigMap recovery verification failed: ' + name)
    cd.audit(app, 'configmap-restored', configmap=name, revision=revision, sha256=expected[1])


def preflight(cd, folder, plan, *, authorize=None):
    if not all(os.getenv(k) == 'true' for k in ('CD_APPLY_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED')):
        return
    selected, _ = deployment_policy.targets(plan)
    gitops = authorize is not None
    if gitops != (os.getenv('CD_GITOPS_ENABLED') == 'true'):
        raise RuntimeError('ConfigMap recovery mode mismatch')
    for app in sorted(selected.keys() & GENERATORS.keys()):
        if gitops and app == 'redis-consumer':
            continue  # GitOps treats the Redis scripts as external runtime mounts.
        token = RESTRICTED.set(app in WEB)
        try:
            recover_app(cd, folder, plan, app, authorize)
        finally:
            RESTRICTED.reset(token)


def recover_app(cd, folder, plan, app, authorize):
    gitops = authorize is not None
    initial = missing(cd, app)
    if not initial:
        return
    if not policy_checks.approved(plan):
        raise RuntimeError('ConfigMap recovery requires current approval')
    if authorize:
        authorize()
    identity = history(cd, app, plan, gitops)
    owner = folder.name
    scopes = release_lock.scopes_for((app,))
    try:
        cd.swap(scopes, '', owner)
    except release_lock.Busy as exc:
        raise policy_checks.Deferred('ConfigMap recovery lock busy') from exc
    try:
        cd.admission(owner, scopes)
        current = targets(cd, app)
        if any(current.get(name) != req for name, req in initial.items()):
            raise RuntimeError('ConfigMap references changed during lock acquisition')
        # Resolve even if another writer created the object while we waited.
        # restore() must compare that object's contents to the verified source.
        originals = resolve(cd, app, initial, identity[2])
        for name, (revision, obj) in originals.items():
            if authorize:
                authorize()
            if not policy_checks.approved(plan) or history(cd, app, plan, gitops) != identity:
                raise RuntimeError('ConfigMap recovery authorization or source changed')
            if targets(cd, app).get(name) != initial[name]:
                raise RuntimeError('ConfigMap recovery target changed')
            cd.admission(owner, scopes)
            restore(cd, app, revision, obj, plan=plan, owner=owner, gitops=gitops)
    except Exception as exc:
        cd.audit(app, 'configmap-recovery-failed', reason=type(exc).__name__)
        raise
    finally:
        cd.swap(scopes, owner, '')
