"""Recreate only missing, versioned ConfigMaps from this application's deployment history."""
from contextvars import ContextVar
from typing import Callable, NamedTuple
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


# Verified dev rendering from the last successful frontend/cloudflared operation.
# Store identities only. The server still fetches the object at the exact revision.
BASELINE = '058ed6fb2b11f3194eab878c088db807b635df12'
BASELINE_DIGESTS = {
    'frontend': {
        'frontend-runtime-49t96gmdft': 'b8cb925af492e515fb87a5f2866741b0b5bf4d28f36259ecdf07e4d4db0d4e04',
        'frontend-envoy-97gt274cg9': '006b068b420cd5618ca6036b1da28600cfede31aea94d5a4b7c4a3bfaaaac97d',
    },
    'cloudflared': {
        'cloudflared-envoy-9hkgdcmtmh': 'f9fdf5f5f9d6d6e0400acd60b7cc73e0a8f393580d9a6e13a8ff59840ea1871b',
    },
}


def synced_sources(app, rev, expected, sync, result):
    pinned = (BASELINE_DIGESTS.get(app) if rev == BASELINE and expected['targetRevision'] == 'dev'
              else None)
    if pinned:
        if sync.get('resources'):
            return {}
        if any(row.get('status') in ('SyncFailed', 'Pruned', 'PruneSkipped')
               for row in result.get('resources') or []):
            return {}
        return {rev: pinned}
    if not result.get('source'):
        return {}
    names = {row['name']: None for row in result.get('resources') or []
             if row.get('kind') == 'ConfigMap' and not row.get('group')
             and row.get('namespace') == 'default' and row.get('status') == 'Synced'
             and not row.get('hookType') and eligible(app, row['name'])}
    return {rev: names} if names else {}


def recovery_sources(app, status, expected):
    """Newest first. None allows ordinary history, otherwise restrict names and hashes."""
    rows = status.get('history') or []
    revisions = {}
    for row in reversed(rows):
        rev = row.get('revision', '')
        if re.fullmatch('[0-9a-f]{40}', rev) and source_ok(row.get('source', {}), expected):
            revisions[rev] = None
    if rows or app not in WEB:
        return revisions

    state = status.get('operationState') or {}
    result = state.get('syncResult') or {}
    sync = (state.get('operation') or {}).get('sync') or {}
    rev = result.get('revision', '')
    if (state.get('phase') != 'Succeeded' or not state.get('finishedAt')
            or not re.fullmatch('[0-9a-f]{40}', rev) or sync.get('dryRun')
            or result.get('sources') or result.get('revisions') or sync.get('sources')
            or sync.get('revisions') or sync.get('manifests')
            or sync.get('revision') not in (None, '', rev, expected['targetRevision'])):
        return {}
    sources = [item['source'] for item in (result, sync) if item.get('source')]
    if any(not source_ok(source, expected) for source in sources):
        return {}
    return synced_sources(app, rev, expected, sync, result)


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
    revisions = recovery_sources(app, status, expected)
    if revisions and not status.get('history'):
        cd.audit(app, 'configmap-last-sync', revision=next(iter(revisions)))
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


def revision_maps(cd, app, rev, requests, allowed):
    originals = {}
    raw = cd.remote('argocd', 'app', 'manifests', app, '--revision', rev)
    docs = [d for d in yaml.safe_load_all(raw) if d and d['metadata'].get('namespace', 'default') == 'default']
    for name in sorted(requests):
        obj = candidate(docs, name, requests[name])
        if obj:
            if allowed and allowed[name] and guard.fingerprint(obj)[1] != allowed[name]:
                raise RuntimeError('ConfigMap baseline mismatch: ' + name)
            originals[name] = (rev, obj)
    return originals


def resolve(cd, app, requests, revisions):
    originals = {}
    for rev, allowed in revisions.items():
        wanted = requests.keys() - originals.keys()
        if allowed is not None:
            wanted &= allowed.keys()
        if not wanted:
            continue
        candidates = {name: requests[name] for name in wanted}
        originals.update(revision_maps(cd, app, rev, candidates, allowed))
        if len(originals) == len(requests):
            break
    for name in sorted(requests.keys() - originals.keys()):
        cd.audit(app, 'configmap-no-source', configmap=name, required=requests[name]['required'])
        if requests[name]['required']:
            raise RuntimeError('missing verified ConfigMap source: ' + name)
    return originals


class RecoveryContext(NamedTuple):
    plan: dict
    owner: str
    gitops: bool


def restore(cd, app, revision, obj, **options):
    context = RecoveryContext(**options)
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
        base = context.plan['gitops_revision' if context.gitops else 'commit']
        receipt = cd.remote('team5-configmap-recover', app, 'main' if context.gitops else 'dev',
                            base, revision, context.owner, name, expected[1])
        if receipt.strip() != 'restored ' + name:
            raise RuntimeError('ConfigMap recovery receipt mismatch')
    else:
        cd.kube('create', '-f', '-', '-o', 'name', body=json.dumps(obj))
    if guard.lookup(cd, [name], reject_deleting=True).get(name) != expected:
        raise RuntimeError('ConfigMap recovery verification failed: ' + name)
    cd.audit(app, 'configmap-restored', configmap=name, revision=revision, sha256=expected[1])


def preflight(cd, folder, plan, *, authorize=None, only=None):
    if not all(os.getenv(k) == 'true' for k in ('CD_APPLY_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED')):
        return
    selected, _ = deployment_policy.targets(plan)
    gitops = authorize is not None
    if gitops != (os.getenv('CD_GITOPS_ENABLED') == 'true'):
        raise RuntimeError('ConfigMap recovery mode mismatch')
    # Always reverify the original Discord plan. Restrict recovery to ready services.
    scope = selected.keys()
    if only is not None:
        if not gitops or not only <= scope:
            raise RuntimeError('invalid ConfigMap recovery scope')
        scope = only
    for app in sorted(scope & GENERATORS.keys()):
        if gitops and app == 'redis-consumer':
            continue  # GitOps treats the Redis scripts as external runtime mounts.
        token = RESTRICTED.set(app in WEB)
        try:
            recover_app(cd, folder, plan, app, authorize)
        finally:
            RESTRICTED.reset(token)


class LockedRecovery(NamedTuple):
    plan: dict
    owner: str
    authorize: Callable[[], None] | None
    scopes: tuple[str, ...]


def restore_locked(cd, app, initial, identity, attempt):
    plan, owner, authorize, scopes = attempt
    gitops = authorize is not None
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
        attempt = LockedRecovery(plan, owner, authorize, scopes)
        restore_locked(cd, app, initial, identity, attempt)
    except Exception as exc:
        cd.audit(app, 'configmap-recovery-failed', reason=type(exc).__name__)
        raise
    finally:
        cd.swap(scopes, owner, '')
