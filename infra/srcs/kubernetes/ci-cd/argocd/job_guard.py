"""Only discount suspended Jobs while their resume is covered by the scoped release policy."""
from copy import deepcopy
from pathlib import Path

import yaml

import release_lock


POLICIES = {'pipeline': release_lock.NAME, 'redis': release_lock.NAME + '-redis'}
POLICY = 'ValidatingAdmissionPolicy'
BINDING = POLICY + 'Binding'


def scopes(job):
    meta, template = job['metadata'], job['spec']['template']
    names = (meta['name'], meta.get('generateName', ''), meta.get('labels', {}).get('app', ''),
             template.get('metadata', {}).get('labels', {}).get('app', ''))
    result = set()
    if (any(n.startswith(('event-replay', 'replay', 'day-close')) for n in names)
            or any('replay' in arg for c in template['spec']['containers']
                   for arg in c.get('command', []) + c.get('args', []))):
        result.add('pipeline')
    if any(n.startswith(('redis-db0', 'redis-recovery')) for n in names):
        result.add('redis')
    return result


def pending(jobs, scope=None):
    if scope is not None and scope not in POLICIES:
        raise ValueError('unexpected job scope')
    for job in jobs:
        needed = scopes(job)
        if scope is not None:
            needed.intersection_update([scope])
        if needed and not any(c['type'] in ('Complete', 'Failed') and c['status'] == 'True'
                              for c in job.get('status', {}).get('conditions', [])):
            yield job, needed


def stopped(job):
    meta, status = job['metadata'], job.get('status', {})
    suspended = [c['status'] for c in status.get('conditions', []) if c['type'] == 'Suspended']
    counts = [status.get(key, 0) for key in ('active', 'ready', 'terminating')]
    return (job.get('kind') == 'Job' and meta.get('namespace', 'default') == 'default'
            and bool(meta.get('uid')) and not meta.get('deletionTimestamp')
            and job['spec'].get('suspend') is True and suspended == ['True']
            and all(type(count) is int and count == 0 for count in counts))


def items(data, kind):
    if (data.get('kind') not in ('List', kind + 'List') or not isinstance(data.get('metadata'), dict)
            or data['metadata'].get('continue') or not isinstance(data.get('items'), list)):
        raise ValueError('incomplete ' + kind + ' inventory')
    return data['items']


def attached(pod, job):
    meta, target = pod['metadata'], job['metadata']
    labels = meta.get('labels', {})
    return (any(ref.get('uid') == target['uid'] or ref.get('kind') == 'Job' and ref.get('name') == target['name']
                for ref in meta.get('ownerReferences', []))
            or any(labels.get(prefix + 'controller-uid') == target['uid']
                   or labels.get(prefix + 'job-name') == target['name']
                   for prefix in ('', 'batch.kubernetes.io/')))


def drained(pods, jobs):
    for pod in pods:
        meta = pod['metadata']
        if pod.get('kind') != 'Pod' or meta.get('namespace', 'default') != 'default':
            raise ValueError('invalid Pod inventory')
        if not meta.get('deletionTimestamp') and pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
            continue
        if any(attached(pod, job) for job in jobs):
            return False
    return True


def normalized(spec):
    """Ignore only API defaults that do not narrow the scope of a policy."""
    result = deepcopy(spec)
    match = result.get('matchConstraints', {})
    for key, value in [('matchPolicy', 'Equivalent'), ('namespaceSelector', {}), ('objectSelector', {})]:
        if match.get(key) == value:
            del match[key]
    for rule in match.get('resourceRules', []):
        if rule.get('scope') == '*':
            del rule['scope']
    return result


def current(obj, target):
    meta = obj['metadata']
    if (obj.get('apiVersion') != target['apiVersion'] or not meta.get('uid') or meta.get('deletionTimestamp')
            or normalized(obj['spec']) != normalized(target['spec'])):
        return False
    if obj['kind'] == BINDING:
        return True
    status = obj.get('status', {})
    rule, = obj['spec']['matchConstraints']['resourceRules']
    return (set(rule['operations']) == {'CREATE', 'UPDATE'} and bool(meta.get('generation'))
            and status.get('observedGeneration') == meta['generation']
            and isinstance(status.get('typeChecking'), dict)
            and not status['typeChecking'].get('expressionWarnings'))


def covered(inventory, names):
    manifest = Path(__file__).with_name('release-lock.yaml')
    expected = {(d['kind'], d['metadata']['name']): d for d in yaml.safe_load_all(manifest.read_bytes())
                if d['kind'] in (POLICY, BINDING) and d['metadata']['name'] in names}
    observed = {}
    for obj in items(inventory, 'Policy'):
        key = obj['kind'], obj['metadata']['name']
        if key in observed:
            raise ValueError('duplicate resume guard')
        observed[key] = obj
    return (len(expected) == 2 * len(names) and expected.keys() <= observed.keys()
            and all(current(observed[key], target) for key, target in expected.items()))


def blocking(inventory, scope=None, *, get=None, evidence=None):
    """Use fresh observations for each pass. Missing proof keeps the existing hold."""
    if not isinstance(inventory.get('items'), list) or inventory.get('metadata', {}).get('continue'):
        raise ValueError('incomplete Job inventory')
    checks = list(pending(inventory['items'], scope))
    jobs = [job for job, _ in checks]
    if not jobs or not all(stopped(job) for job in jobs) or (get is None and not evidence):
        return jobs
    items(inventory, 'Job')
    names = {POLICIES[s] for _, required in checks for s in required}
    resources = [f'{kind.lower()}/{name}' for name in sorted(names) for kind in (POLICY, BINDING)]
    policies = get(*resources) if get is not None else evidence['policies']
    if not covered(policies, names):
        return jobs
    pods = get('pods') if get is not None else evidence['pods']
    return [] if drained(items(pods, 'Pod'), jobs) else jobs
