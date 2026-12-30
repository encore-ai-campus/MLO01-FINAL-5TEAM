"""Shared work protection and the exclusive slots required by each release target."""

NAME = 'team5-release-lock'
SCHEMA = 'scoped-v1'
PIPELINE = ('pipeline', 'redis', 'airflow')
SCOPES = {
    'frontend': ('frontend',),
    'backend': ('backend',),
    'cloudflared': ('tunnel',),
    'cart-worker': ('cart', 'redis'),
    'conversion-request-worker': ('conversion',),
    'airflow-worker-release': ('airflow',),
    'mlflow': ('mlflow', 'airflow'),
    **dict.fromkeys(('live-decision', 'redis-consumer', 'spark', 'spark-nov-full', 'delta', 'feedback-bronze-1216',
                     'spark-decision', 'spark-delta', 'airflow', 'airflow-task-release',
                     'replay', 'day-close'), PIPELINE),
}
ACTIVITY = {'pipeline': ('pipeline_idle',), 'redis': ('redis_idle',),
            'airflow': ('tasks_idle', 'training_idle')}
SLOTS = {scope for group in SCOPES.values() for scope in group}
PROBES = {'pipeline': ('Job', 'event-replay-'), 'redis': ('Job', 'redis-db0-'),
          'airflow': ('Pod', '')}


class Busy(RuntimeError):
    """Another release holds one of the requested slots."""


def scopes_for(apps):
    return tuple(sorted({scope for app in apps for scope in SCOPES[app]}))


def activity_fields(scopes):
    return tuple(field for scope in scopes for field in ACTIVITY.get(scope, ()))


def check_owners(cm, scopes, expected):
    data = cm['data']
    if (not scopes or not set(scopes) <= SLOTS or data.get('owner') != SCHEMA
            or not SLOTS <= data.keys()):
        raise RuntimeError('scoped release lock is missing or incompatible')
    mismatched = [scope for scope in scopes if data[scope] != expected]
    if mismatched:
        if expected == '' and all(isinstance(data[scope], str) for scope in mismatched):
            raise Busy('occupied scopes: ' + ', '.join(mismatched))
        raise RuntimeError('deployment lock ownership lost')


def change_owners(cm, scopes, expected, new):
    """Test the object identity and selected owners in the same atomic patch."""
    check_owners(cm, scopes, expected)
    if not (expected == '' or new == '') or expected == new:
        raise ValueError('invalid release lock transition')
    patch = [{'op': 'test', 'path': '/metadata/uid', 'value': cm['metadata']['uid']},
             {'op': 'test', 'path': '/data/owner', 'value': SCHEMA}]
    for scope in scopes:
        path = '/data/' + scope
        patch.append({'op': 'test', 'path': path, 'value': expected})
        patch.append({'op': 'replace', 'path': path, 'value': new})
    return patch


def dry_run_request(scope, owner):
    kind, prefix = PROBES[scope]
    pod = dict(restartPolicy='Never', containers=[{'name': 'check', 'image': 'example.invalid/test'}])
    meta = dict(name=prefix + 'cd-check-' + owner,
                labels={'app': 'airflow-task'} if kind == 'Pod' else {})
    return dict(kind=kind, apiVersion='v1' if kind == 'Pod' else 'batch/v1',
                metadata=meta, spec=pod if kind == 'Pod' else {'template': {'spec': pod}})
