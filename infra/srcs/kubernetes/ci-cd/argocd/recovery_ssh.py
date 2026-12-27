"""Forced command for the web ConfigMap recovery phase. No shell or client YAML."""
import json
import os
import re
import shlex
import subprocess
import sys
from typing import NamedTuple

import yaml

import configmap_recovery as recovery
import configmap_guard as guard
import release_lock as lock


APPS = ('frontend', 'backend', 'cloudflared')
SCOPES = {lock.scopes_for((app,))[0] for app in APPS}


def require(ok):
    if not ok:
        raise ValueError('denied')


class Server:
    def run(self, args, body=''):
        return subprocess.run(args, input=body, text=True, capture_output=True,
                              timeout=60, check=True).stdout

    def kube(self, *args, body=''):
        return self.run(['/usr/bin/kubectl', '--kubeconfig=/etc/team5/recovery.kubeconfig',
                         '-n', 'default', *args], body)

    def get(self, *args):
        return json.loads(self.kube('get', *args, '-o', 'json'))

    def remote(self, *args):
        return self.run(['/usr/local/bin/argocd', '--config', '/etc/team5/recovery.argocd',
                         *(a for a in args[1:] if a != '--refresh')])

    def audit(self, *args, **kwargs):
        pass  # Jenkins records the verified receipt, never dump a manifest here.


class RestoreRequest(NamedTuple):
    app: str
    mode: str
    base: str
    revision: str
    owner: str
    name: str
    digest: str


def restore(server, request):
    app, mode, base, rev, owner, name, digest = request
    require(app in APPS and mode in ('dev', 'main') and recovery.eligible(app, name))
    require(all(re.fullmatch('[a-f0-9]{40}', s) for s in (base, rev)))
    require(re.fullmatch('[a-f0-9]{32}', owner) and re.fullmatch('[a-f0-9]{64}', digest))
    scopes = lock.scopes_for((app,))
    lock.check_owners(server.get('configmap', lock.NAME), scopes, owner)
    plan = dict(commit=base, gitops_revision=base)
    identity = recovery.history(server, app, plan, mode == 'main')
    require(rev in identity[2])
    target = recovery.missing(server, app)[name]
    actual, obj = recovery.resolve(server, app, {name: target}, identity[2])[name]
    require(actual == rev and guard.fingerprint(obj)[1] == digest)
    require(recovery.history(server, app, plan, mode == 'main') == identity)
    require(recovery.targets(server, app).get(name) == target)
    lock.check_owners(server.get('configmap', lock.NAME), scopes, owner)
    server.kube('create', '-f', '-', '-o', 'name', body=json.dumps(obj))
    require(guard.lookup(server, [name], reject_deleting=True).get(name) == guard.fingerprint(obj))
    return 'restored ' + name


def change_lock(server, raw):
    patch = json.loads(raw)
    require(isinstance(patch, list) and len(patch) == 4)
    scope = patch[2]['path'].split('/')[-1]
    old, new = patch[2]['value'], patch[3]['value']
    require(scope in SCOPES and re.fullmatch('[0-9a-f]{32}', old or new))
    expected = lock.change_owners(server.get('configmap', lock.NAME), (scope,), old, new)
    require(patch == expected)
    server.kube('patch', 'configmap', lock.NAME, '--type=json', '-p', json.dumps(expected))
    return 'locked' if new else 'released'


def workload(item, kind):
    # The client needs only ConfigMap refs, not env values, commands or pod logs.
    meta = item['metadata']
    result = {'metadata': {k: meta[k] for k in ('uid', 'name', 'namespace', 'ownerReferences', 'deletionTimestamp') if k in meta}}
    spec = item['spec']
    pod = spec if kind == 'pods' else spec['template']['spec']
    refs = {}
    guard.collect(pod, refs, {})
    container = dict(envFrom=[dict(configMapRef=dict(name=n)) for n in refs],
                     env=[dict(valueFrom=dict(configMapKeyRef=dict(name=n, key=k)))
                          for n, keys in refs.items() for k in keys])
    projected = {'containers': [container]}
    if kind == 'pods':
        result.update(spec=projected, status=dict(phase=item['status'].get('phase')))
    else:
        result['spec'] = dict(template=dict(spec=projected))
        if kind == 'deployment':
            result['spec']['selector'] = spec['selector']
        else:
            result['spec']['replicas'] = spec.get('replicas')
            result['status'] = dict(replicas=item['status'].get('replicas'))
    return result


def dispatch_kube(server, op):
    if len(op) == 6 and op[:5] == ['patch', 'configmap', lock.NAME, '--type=json', '-p']:
        return change_lock(server, op[5])
    require(op[:1] == ['get'] and op[-2:] == ['-o', 'json'])
    query = op[1:-2]
    if query == ['configmap', lock.NAME]:
        return server.kube(*op)
    if query[0] == 'configmap' and query[-1] == '--ignore-not-found':
        require(len(query) > 2 and all(any(recovery.eligible(app, n) for app in APPS)
                                       for n in query[1:-1]))
        return server.kube(*op)
    if query[0] == 'deployment':
        require(len(query) == 2 and query[1] in APPS)
    else:
        require(query[0] in ('pods', 'replicasets') and len(query) == 3
                and query[1] == '-l' and query[2] in {'app=' + a for a in APPS})
    result = server.get(*query)
    if query[0] == 'deployment':
        return json.dumps(workload(result, query[0]))
    return json.dumps(dict(items=[workload(item, query[0]) for item in result['items']]))


def dispatch(server, command):
    require(0 < len(command) <= 8192)
    args = shlex.split(command)
    if args[:1] == ['team5-configmap-recover'] and len(args) == 8:
        return restore(server, RestoreRequest(*args[1:]))
    if args[:3] == ['kubectl', '-n', 'default']:
        return dispatch_kube(server, args[3:])
    require(len(args) >= 4 and args[:2] == ['argocd', 'app'] and args[3] in APPS)
    app = args[3]
    # Avoid Argo refresh writes on the restricted read-only account.
    if args[2:] == ['get', app, '--refresh', '-o', 'json']:
        return server.remote('argocd', 'app', 'get', app, '-o', 'json')
    require(args[2:5] == ['manifests', app, '--revision'] and len(args) == 6
            and re.fullmatch('[0-9a-f]{40}', args[5]))
    live = json.loads(server.remote('argocd', 'app', 'get', app, '-o', 'json'))
    mode = live['spec']['source']['targetRevision']
    require(mode in ('dev', 'main'))
    base = live['status']['sync']['revision']
    plan = dict(commit=base, gitops_revision=base)
    allowed = recovery.history(server, app, plan, mode == 'main')[2][args[5]]
    docs = yaml.safe_load_all(server.remote(*args))
    return yaml.safe_dump_all(workload(d, 'deployment') | {'kind': 'Deployment'} if d['kind'] == 'Deployment'
                              else d for d in docs if d and
                              ((d['kind'] == 'Deployment' and d['metadata']['name'] == app)
                               or (d['kind'] == 'ConfigMap' and recovery.eligible(app, d['metadata']['name'])
                                   and (allowed is None or d['metadata']['name'] in allowed))))


if __name__ == '__main__':
    command = os.environ.get('SSH_ORIGINAL_COMMAND', '')
    os.environ.clear()
    os.environ.update(PATH='/usr/local/bin:/usr/bin:/bin', HOME='/var/lib/team5-recovery', LANG='C.UTF-8')
    try:
        print(dispatch(Server(), command))
    except Exception:
        sys.exit('recovery request denied or failed')
