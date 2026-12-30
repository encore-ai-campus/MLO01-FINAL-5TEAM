"""Read-only ConfigMap retention checks for the Deployment rollout journal."""
import hashlib
import json
import re

from external_refs import references


def collect(pod, required, optional):
    for kind, name, keys, soft in references(pod):
        if kind == 'configmap':
            target = optional if soft else required
            target.setdefault(name, set()).update(keys)


def fingerprint(item):
    data = [item.get('data', {}), item.get('binaryData', {})]
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return set(data[0]) | set(data[1]), digest


def lookup(cd, names, *, reject_deleting=False):
    """Read only named ConfigMaps. Never return the payload to the audit writer."""
    if not all(re.fullmatch('[a-z0-9][a-z0-9.-]*', n) for n in names):
        raise ValueError('invalid ConfigMap name')
    # The SSH guard caps each request at 80 names. Check all retained revisions.
    ordered = sorted(names)
    result = {}
    for start in range(0, len(ordered), 80):
        result.update(_lookup_batch(cd, ordered[start:start + 80], reject_deleting))
    return result


def _lookup_batch(cd, names, reject_deleting):
    raw = cd.kube('get', 'configmap', *names, '--ignore-not-found', '-o', 'json')
    # kubectl --ignore-not-found can return no object for one absent name.
    if not raw.strip() and len(names) == 1:
        return {}
    obj = json.loads(raw)
    items = obj['items'] if obj['kind'] in ('List', 'ConfigMapList') else [obj]
    found = {}
    for item in items:
        meta = item['metadata']
        name = meta['name']
        if (item['kind'] != 'ConfigMap' or name not in names or name in found
                or meta.get('namespace', 'default') != 'default'):
            raise ValueError('unexpected ConfigMap inventory')
        if meta.get('deletionTimestamp'):
            if reject_deleting:
                raise RuntimeError('ConfigMap deletion in progress: ' + name)
            continue
        found[name] = fingerprint(item)
    return found


def unavailable(found, needed):
    return sorted(name for name, keys in needed.items()
                  if name not in found or not set(keys) <= found[name][0])


def pod_selector(deployment):
    labels = deployment['spec']['selector']['matchLabels']
    return ','.join(k + '=' + v for k, v in labels.items())


def inventory(cd, deployment, selector, pods):
    meta = deployment['metadata']
    uid = meta['uid']
    active, history, optional = {}, {}, {}
    collect(deployment['spec']['template']['spec'], active, optional)
    template = set(active) | set(optional)
    for pod in pods:
        if pod['status'].get('phase') not in ('Succeeded', 'Failed'):
            collect(pod['spec'], active, optional)

    owned = []
    for rs in cd.get('replicasets', '-l', selector)['items']:
        owners = rs['metadata'].get('ownerReferences', [])
        if not any(o.get('controller') and o['kind'] == 'Deployment' and o['uid'] == uid for o in owners):
            continue
        owned.append(rs['metadata']['name'])
        idle = rs['spec'].get('replicas') == 0 and rs['status'].get('replicas') == 0
        collect(rs['spec']['template']['spec'], history if idle else active, optional)
    if not owned:
        raise RuntimeError('no owned ReplicaSet for ' + meta['name'])

    return active, history, optional, template, owned


def freeze_references(active, history, optional, found):
    for refs in (history, optional):
        for name, keys in refs.items():
            if name in found:
                active.setdefault(name, set()).update(keys & found[name][0])
    retained = {name: sorted(keys) for name, keys in active.items()}
    return retained


def check(cd, app, deployment, pods, previous=None):
    meta = deployment['metadata']
    active, history, optional, template, owned = inventory(cd, deployment, pod_selector(deployment), pods)
    # Recheck even if a pod disappeared or revisionHistoryLimit evicted its ReplicaSet.
    retained = previous['protected'] if previous is not None else {}
    found = lookup(cd, active.keys() | history.keys() | optional.keys() | retained.keys())
    blocked = sorted(set(unavailable(found, active) + unavailable(found, retained)))
    stale = unavailable(found, history)
    cd.audit(app, 'configmap-retention', deployment=meta['name'], replicaSets=sorted(owned),
             available=sorted(found), missing=blocked, unavailableHistory=stale,
             optional=unavailable(found, optional))
    if blocked:
        raise RuntimeError('required ConfigMap or keys unavailable: ' + ', '.join(blocked))

    # Freeze the original protection list for this attempt. New ReplicaSets must not
    # invalidate a rollback just because the history grew during the rollout.
    if previous is None:
        retained = freeze_references(active, history, optional, found)
    return dict(protected=retained, current={n: found[n][1] for n in template if n in found})


def before_change(cd, app, state):
    """After drains and locks, refuse to start if a rollback dependency was lost."""
    for name, prior in state.get('configmaps', {}).items():
        found = lookup(cd, prior['protected'])
        missing = unavailable(found, prior['protected'])
        changed = sorted(n for n, digest in prior['current'].items()
                         if n in found and found[n][1] != digest)
        if missing or changed:
            cd.audit(app, 'configmap-changed', deployment=name, missing=missing, changed=changed)
            raise RuntimeError('ConfigMap changed before promotion')
