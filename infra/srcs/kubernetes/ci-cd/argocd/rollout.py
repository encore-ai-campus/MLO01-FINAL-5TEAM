"""Journaled Jenkins CD. Credentials and raw manifests never enter the artifact."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple
import uuid

import yaml

import configmap_guard
import configmap_recovery
import release
import operator_cd
import policy_checks
import deployment_policy
import release_lock
import worker_drain

HERE = Path(__file__).resolve().parent
REPORT = Path('.ci-results/deployment.jsonl')
SAFE = {'frontend', 'backend', 'cart-worker', 'conversion-request-worker', *release.TEMPLATES}
CHECK = {'frontend': 'django', 'backend': 'fastapi', 'airflow': 'scheduler', 'mlflow': 'mlflow',
         'cart-worker': 'cart-worker', 'conversion-request-worker': 'worker'}
CONTAINER_POLICY = json.loads((HERE / 'container-policy.json').read_bytes())
DIGEST = re.compile(r'@sha256:[0-9a-f]{64}$')


def need(value, message):
    if not value:
        raise RuntimeError(message)


def audit(app, event, **data):
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    row = dict(time=datetime.now(timezone.utc).isoformat(), app=app, event=event, **data)
    with REPORT.open('a', encoding='utf8') as log:
        print(json.dumps(row, sort_keys=True), file=log, flush=True)
    print(app, event, flush=True)


class RemoteFailure(RuntimeError):
    def __init__(self, result):
        self.category = ('ssh-transport' if result.returncode == 255 else
                         'ssh-denied-or-probe-failed' if 'GitOps SSH request denied or failed' in result.stderr
                         else 'remote-command-failed')
        super().__init__(self.category)


def remote(*args, body='', denied=False):
    env = os.environ
    user = 'team5-recovery' if configmap_recovery.RESTRICTED.get() else env['ARGO_SSH_USER']
    cmd = ['ssh', '-oBatchMode=yes', '-oConnectTimeout=10', '-oStrictHostKeyChecking=yes',
           '-oIdentitiesOnly=yes', '-oForwardAgent=no', '-oUserKnownHostsFile=' + env['ARGO_SSH_HOST_KEYS'],
           '-i', env['ARGO_SSH_KEY'], '--', user + '@192.168.0.228', shlex.join(args)]
    res = subprocess.run(cmd, input=body, text=True, capture_output=True, timeout=360)
    if denied:
        need(res.returncode and 'team5-release-in-progress/' + denied in res.stderr,
             'admission not enforced for ' + denied)
    elif res.returncode:
        raise RemoteFailure(res)
    return res.stdout


def kube(*args, **kwargs):
    return remote('kubectl', '-n', 'default', *args, **kwargs)


def get(*args):
    return json.loads(kube('get', *args, '-o', 'json'))


def swap(scopes, expected, new):
    cm = get('configmap', release_lock.NAME)
    patch = release_lock.change_owners(cm, scopes, expected, new)
    kube('patch', 'configmap', release_lock.NAME, '--type=json', '-p', json.dumps(patch))


def admission(owner, scopes):
    release_lock.check_owners(get('configmap', release_lock.NAME), scopes, owner)
    for scope in scopes:
        if scope in release_lock.PROBES:
            body = release_lock.dry_run_request(scope, owner)
            kube('create', '--dry-run=server', '-f', '-', body=json.dumps(body), denied=scope)
    policy_checks.check_lock_activity(sys.modules[__name__], scopes)


def containers(pod):
    return pod.get('initContainers', []) + pod['containers']


def rendered_images(app, revision):
    manifests = remote('argocd', 'app', 'manifests', app, '--revision', revision)
    matches = [doc for doc in yaml.safe_load_all(manifests) if doc and doc['kind'] == 'Deployment'
               and doc['metadata']['name'] == app and doc['metadata'].get('namespace', 'default') == 'default']
    need(len(matches) == 1, 'expected exactly one rendered Deployment: ' + app)
    return {c['name']: c['image'] for c in containers(matches[0]['spec']['template']['spec'])}


def policy_images(app, images, expected, desired):
    policy = CONTAINER_POLICY[app]
    required = {container for container, rule in policy.items() if not rule.get('optional')}
    need(required <= images.keys() <= policy.keys(), 'container policy differs from live deployment')
    if desired is not None:
        need(images.keys() == desired.keys(), 'container policy differs from rendered deployment')
    released = {images[c] for c, rule in policy.items() if c in images and rule['image'] == 'release'}
    need(len(released) <= 1, 'mixed release images')
    for container, image in images.items():
        rule = policy[container]
        source = rule['image']
        need(source in ('release', 'manifest'), 'unknown container image source: ' + container)
        if desired is not None:
            need(desired[container] == image, 'unexpected rendered image: ' + container)
        if expected is not None and source == 'release':
            need(expected == image, 'unexpected release image: ' + container)


def deployment_images(name, app, spec, expected, desired):
    images = {c['name']: c['image'] for c in containers(spec['template']['spec'])}
    need(all(DIGEST.search(img) for img in images.values()), 'missing immutable image')
    # The companion recovery watcher has its own container and image contract.
    if name == 'redis-recovery-watcher' and app == 'redis-consumer' and desired is not None:
        desired = {'watcher': desired['redis-consumer']}
    policy = CONTAINER_POLICY.get(app) if name != 'redis-recovery-watcher' else None
    if policy:
        policy_images(app, images, expected, desired)
    else:
        if desired is not None:
            need(images == desired, 'unexpected rendered image: ' + name)
        if expected:
            need(all(ref == expected for ref in images.values()), 'unexpected image')
    return images, policy


class RolloutPending(RuntimeError):
    pass


def ready(condition, reason):
    if not condition:
        raise RolloutPending(reason)


class ProbeExecutionError(RuntimeError):
    # A lost SSH reply cannot prove that the in-pod check did not execute.
    def __init__(self, failure):
        self.category = getattr(failure, 'category', 'ssh-transport')
        super().__init__(self.category)


def execute_probe(app, pod):
    try:
        raw = kube('exec', '-i', pod['metadata']['name'], '-c', CHECK[app], '--', 'python', '-B', '-',
                   app, body=(HERE / 'service_probe.py').read_text(encoding='utf8'))
    except (RemoteFailure, subprocess.TimeoutExpired, TimeoutError, ConnectionError) as exc:
        raise ProbeExecutionError(exc) from exc
    return json.loads(raw.strip().splitlines()[-1])


class Inspection(NamedTuple):
    desired: dict | None = None
    probe: bool = True
    previous: dict | None = None


def inspect_deploy(name, app, expected, **options):
    inspection = Inspection(**options)
    obj = get('deployment', name)
    spec = obj['spec']
    n = spec['replicas']
    status = obj['status']
    ready(n >= (2 if app in ('frontend', 'backend') else 1) and
         status['observedGeneration'] == obj['metadata']['generation'] and
         all(status[k] == n for k in ['updatedReplicas', 'availableReplicas', 'readyReplicas']),
         'rollout not ready')
    images, policy = deployment_images(name, app, spec, expected, inspection.desired)
    selector = configmap_guard.pod_selector(obj)
    selected = get('pods', '-l', selector)['items']
    maps = configmap_guard.check(sys.modules[__name__], app, obj, selected, inspection.previous)
    pods = [p for p in release.non_evicted_pods(selected) if not p['metadata'].get('deletionTimestamp')]
    ready(len(pods) == n, 'pod count')
    ready(all(release.pod_ready(p) for p in pods), 'pod not ready')
    for p in pods:
        need({c['name']: c['image'] for c in containers(p['spec'])} == images, 'mixed pod images')
        stats = p['status']
        ready(all(c['ready'] and c.get('imageID') for c in stats['containerStatuses'])
             and len(stats['containerStatuses']) == len(p['spec']['containers']), 'container not ready')
        observed = stats['containerStatuses'] + stats.get('initContainerStatuses', [])
        need({c['name'] for c in observed} == set(images), 'missing runtime images')
        for entry in observed:
            container = entry['name']
            need(entry['imageID'].endswith(images[container].split('@')[-1]), 'runtime digest mismatch')
            if policy:
                method = policy[container]['verify']
                if method == 'completed':
                    state = entry['state'].get('terminated', {})
                    need(state.get('exitCode') == 0, 'init container did not complete: ' + container)
                else:
                    need(method == 'ready' and entry['ready'], 'container did not pass readiness: ' + container)
    # Complete all readiness checks before the first potentially stateful probe.
    facts = [execute_probe(app, p) for p in pods] if inspection.probe and app in CHECK else []
    return images, facts, maps


def web_recovery_state(app, desired):
    # A broken route on the old version must not block its replacement.
    images, _, maps = inspect_deploy(app, app, None, desired=desired, probe=False)
    return {app: images, 'configmaps': {app: maps}}


def inspect_app(app, refs, *, desired=None, previous=None):
    result = {}
    if app in release.TEMPLATES:
        cm = get('configmap', release.TEMPLATES[app])['data']
        key = 'daily-task.yaml' if app == 'airflow-task-release' else 'job.yaml'
        template = yaml.safe_load(cm[key])
        pod = template['spec'] if key == 'daily-task.yaml' else template['spec']['template']['spec']
        image = cm.get('image') or pod['containers'][0]['image']
        need(DIGEST.search(image) and refs.get(app, image) == image and
             all(c['image'] == image for c in containers(pod)), 'template image')
        return {'template': image, 'checksum': hashlib.sha256(cm[key].encode()).hexdigest()}
    for name, _ in release.WORKLOADS.get(app, [(app, [])]):
        baseline = previous['configmaps'][name] if previous is not None else None
        images, facts, maps = inspect_deploy(name, app, refs.get(app), desired=desired, previous=baseline)
        result.setdefault('configmaps', {})[name] = maps
        result[name] = images
        if app == 'backend':
            need(facts and all(f == facts[0] for f in facts), 'model mismatch between pods')
            for model in ('rec_model', 'conversion_model'):
                version, digest = facts[0][model]
                need(version and re.fullmatch('[a-f0-9]{64}', digest), 'invalid model evidence')
            result['models'] = facts[0]
        if app == 'airflow':
            data = get('configmap', 'airflow-worker-release')['data']
            need(all(f['worker'] == data['image'] and f['commit'] == data['gitCommit'] for f in facts)
                 and refs.get('airflow-worker-release', data['image']) == data['image'], 'worker mismatch')
            result['training'] = data['image']
        if app == 'frontend':
            allowed = {'verified'} if refs.get(app) else {'verified', 'legacy-verified'}
            need(facts and all(f.get('payment_schema') in allowed for f in facts), 'payment schema not verified')
            need(all(all(f.get(key) is True for key in ('catalog', 'detail', 'css')) for f in facts),
                 'storefront not verified')
        if facts:
            audit(app, 'probed', observations=facts)
    return result


def validate_probe(app):
    # Retry only the read-only protocol. Never replay a mutation on a lost connection.
    for attempt in range(3):
        try:
            return check_probe_targets(app)
        except (RemoteFailure, subprocess.TimeoutExpired) as exc:
            reason = getattr(exc, 'category', 'ssh-transport')
            retry = reason == 'ssh-transport' and attempt < 2
            audit(app, 'probe-retry' if retry else 'probe-failed', reason=reason, attempt=attempt + 1)
            if not retry:
                raise
            time.sleep(2 ** attempt)


def check_probe_targets(app):
    if app not in CHECK:
        return
    label = 'airflow-control' if app == 'airflow' else app
    pods = get('pods', '-l', 'app=' + label)['items']
    running = [p for p in release.non_evicted_pods(pods)
               if p['status']['phase'] == 'Running' and not p['metadata'].get('deletionTimestamp')]
    need(running, 'no running probe target')
    script = (HERE / 'service_probe.py').read_text(encoding='utf8')
    for pod in running:
        result = remote('team5-probe-check', app, pod['metadata']['name'], CHECK[app], body=script)
        need(result.strip() == 'accepted', 'probe protocol mismatch')


def capture_recovery(app, *, desired=None):
    if app in ('frontend', 'backend'):
        return retry_inspection(app, lambda: web_recovery_state(app, desired))
    return verify(app, {}, desired=desired)


def verify(app, refs, prior=None, *, desired=None, baseline=None):
    def inspect():
        state = inspect_app(app, refs, desired=desired, previous=prior if prior is not None else baseline)
        if prior is not None:
            # The recovery probe ran above. Compare only evidence available before deployment.
            if app == 'backend' and 'models' not in prior:
                state.pop('models')
            need(state == prior, 'recovery differs from original')
        return state

    return retry_inspection(app, inspect)


def retry_inspection(app, inspect):
    for attempt in range(6):
        try:
            return inspect()
        except ProbeExecutionError as exc:
            audit(app, 'probe-failed', reason=exc.category, attempt=attempt + 1)
            raise
        except (RemoteFailure, subprocess.TimeoutExpired, TimeoutError, ConnectionError) as exc:
            reason = getattr(exc, 'category', 'ssh-transport')
            retry = reason == 'ssh-transport' and attempt < 2
            audit(app, 'probe-retry' if retry else 'probe-failed', reason=reason, attempt=attempt + 1)
            if not retry:
                raise
            time.sleep(2 ** attempt)
        except Exception as exc:
            if attempt == 5 or (app in ('frontend', 'backend') and not isinstance(exc, RolloutPending)):
                raise
            time.sleep(5)


def expected_source(source, ops):
    doc = {'spec': {'source': json.loads(json.dumps(source))}}
    for op in ops:
        if op['op'] == 'test':
            continue
        parts = op['path'].split('/')[1:]
        node = doc
        for key in parts[:-1]:
            node = node[int(key)] if isinstance(node, list) else node[key]
        last = parts[-1]
        if op['op'] == 'remove':
            node.pop(int(last))
        elif last == '-':
            node.append(op['value'])
        else:
            node[last] = op['value']
    return doc['spec']['source']


def approved_pair(value, source, base):
    # Each entry is independently reviewed. Never combine halves of different approvals.
    if not isinstance(value, list) or not value:
        return False
    if isinstance(value[0], str):
        return value == [source, base]
    pairs = value
    valid = all(isinstance(pair, list) and len(pair) == 2 and
                all(isinstance(v, str) and re.fullmatch('[0-9a-f]{40}', v) for v in pair) for pair in pairs)
    return valid and [source, base] in pairs


def require_recovery(apps, source, base):
    """The whole changed batch must be reversible with the approved revisions."""
    required = sorted(set(apps) - SAFE)
    if not required:
        return
    try:
        pairs = json.loads(os.getenv('CD_RECOVERY_PAIRS', '{}'), object_pairs_hook=release.unique)
    except ValueError:
        raise RuntimeError('invalid CD_RECOVERY_PAIRS') from None
    need(isinstance(pairs, dict), 'invalid CD_RECOVERY_PAIRS')
    missing = [name for name in required if not approved_pair(pairs.get(name), source, base)]
    need(not missing, 'missing recovery compatibility: ' + ', '.join(missing))


def check_recovery(plan, apps, base):
    """Reject an image/DAG candidate before any write or transition to applying."""
    try:
        require_recovery(apps, plan['commit'], base)
    except RuntimeError as exc:
        audit('batch', 'recovery-blocked', reason=str(exc), base=base, source=plan['commit'])
        if os.getenv('CD_MANAGE_PENDING') == 'true':
            import pending_cd
            pending_cd.success.require_mount()
            pending_cd.recovery_blocked(pending_cd.success.ROOT, pending_cd.success.OUT, int(time.time()), plan)
        raise


def previous_revision(current):
    history = current['status']['history'][-1]
    revision = history['revision']
    need(re.fullmatch('[0-9a-f]{40}', revision), 'invalid previous revision')
    need(history['source'] == current['spec']['source'], 'previous release differs from app overrides')
    return revision


def snapshot(app, current, ops):
    revision = previous_revision(current)
    source = current['spec']['source']
    baseline = capture_recovery(app)
    audit(app, 'baseline', revision=revision, state=baseline,
          sourceSHA256=hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest())
    return dict(source=source, revision=revision, state=baseline, target=expected_source(source, ops),
                uid=current['metadata']['uid'], destination=current['spec']['destination'])


def stream_proof(app, folder):
    name, names = release.WORKLOADS[app][0]
    old = json.loads((folder / (app + '.baseline')).read_bytes())
    current = policy_checks.stream_state(sys.modules[__name__], app, name, names[0])
    need(current == old, 'stream progressed or changed; manual compatibility review required')


def restore(app, record, owner, folder, revision):
    need(os.getenv('CD_GITOPS_ENABLED') != 'true', 'direct restore disabled for GitOps')
    admission(owner, release_lock.scopes_for((app,)))
    if app not in SAFE:
        require_recovery([app], revision, record['revision'])
        if app in release.PENDING:
            operator_cd.legacy_guard(sys.modules[__name__], app)
            stream_proof(app, folder)
        if app == 'airflow':
            kube('exec', 'deployment/airflow', '-c', 'scheduler', '--', 'test', '!', '-e',
                 '/opt/airflow/shared/.ml-image-release')
    current = json.loads(remote('argocd', 'app', 'get', app, '--refresh', '-o', 'json'))
    spec = current['spec']
    need(current['metadata']['uid'] == record['uid'] and spec['destination'] == record['destination']
         and spec['project'] == 'default' and not spec.get('sources') and not current.get('operation')
         and spec.get('syncPolicy', {}).get('automated') is None and not current['metadata'].get('deletionTimestamp')
         and spec['source'] in (record['target'], record['source'])
         and current['status']['history'][-1]['revision'] in (revision, record['revision']),
         'concurrent operation or configuration drift')
    if app in worker_drain.WORKERS:
        cd = sys.modules[__name__]
        worker_drain.wait(cd, folder, app)
        fresh = json.loads(remote('argocd', 'app', 'get', app, '--refresh', '-o', 'json'))
        need(fresh['metadata']['uid'] == current['metadata']['uid']
             and fresh['spec'] == spec and not fresh.get('operation')
             and not fresh['metadata'].get('deletionTimestamp')
             and fresh['status']['history'][-1] == current['status']['history'][-1],
             'application changed during recovery drain')
        current = fresh
        worker_drain.verify(cd, folder, app)
    args = ('argocd', 'app')
    if spec['source'] != record['source']:
        patch = [{'op': 'test', 'path': '/metadata/resourceVersion', 'value': current['metadata']['resourceVersion']},
                 {'op': 'replace', 'path': '/spec/source', 'value': record['source']}]
        remote(*args, 'patch', app, '--type', 'json', '--patch', json.dumps(patch))
    resources = []
    if app in release.PENDING:
        for name, _ in release.WORKLOADS[app]:
            resources.extend(['--resource', 'apps:Deployment:' + name])
    operator_cd.legacy_guard(sys.modules[__name__], app)
    remote(*args, 'sync', app, '--revision', record['revision'], *resources, '--timeout', '300')
    remote(*args, 'wait', app, '--operation', '--health', '--timeout', '300')
    final = json.loads(remote(*args, 'get', app, '--refresh', '-o', 'json'))
    status = final['status']
    need(final['spec']['source'] == record['source'] and not final['spec'].get('sources')
         and final['spec'].get('syncPolicy', {}).get('automated') is None
         and status['health']['status'] == 'Healthy'
         and status['operationState']['phase'] == 'Succeeded'
         and status['operationState']['syncResult']['revision'] == record['revision'], 'restore revision')
    operator_cd.legacy_guard(sys.modules[__name__], app)
    verify(app, {}, record['state'])
    if app in release.PENDING:
        stream_proof(app, folder)
    audit(app, 'restored', revision=record['revision'], state=record['state'])


def hook(folder, action, app, work):
    plan = json.loads((work / 'stream-plan').read_bytes())
    item = plan['applications'][app]
    need(item['action'] in ('sync', 'guarded'), 'unexpected app')
    record = folder / (app + '.json')
    if action in ('drain', 'start', 'pre-sync'):
        admission(folder.name, release_lock.scopes_for((app,)))
        need(record.is_file(), 'snapshot required')
    operator_cd.legacy_guard(sys.modules[__name__], app)
    if action == 'pre-sync':
        need(app in operator_cd.LEGACY, 'unexpected pre-sync target')
        return
    cd = sys.modules[__name__]
    if action == 'save':
        if app in worker_drain.WORKERS:
            spec = policy_checks.rendered(cd, app, plan['commit'])
            worker_drain.check_spec(spec)
            need(spec['template']['spec'].get('terminationGracePeriodSeconds', 0) >= 90,
                 'worker termination grace is too short')
        value = snapshot(app, json.loads((work / (app + '.json')).read_bytes()),
                         json.loads((work / (app + '.patch')).read_bytes()))
        require_recovery([app], plan['commit'], value['revision'])
        record.write_text(json.dumps(value), encoding='utf8')
        if app in release.PENDING:
            (folder / (app + '.baseline')).write_bytes((work / (app + '.baseline')).read_bytes())
            audit(app, 'checkpoint-before', positions=json.loads((work / (app + '.baseline')).read_bytes())['positions'])
    elif action == 'drain':
        need(app in worker_drain.WORKERS, 'unexpected drain target')
        worker_drain.wait(cd, folder, app)
    elif action == 'start':
        policy_checks.enforce(cd, plan, app=app)
        worker = {'frontend': 'cart-worker', 'backend': 'conversion-request-worker'}.get(app, app)
        if worker in worker_drain.WORKERS and plan['applications'].get(worker, {}).get('action') == 'sync':
            worker_drain.verify(cd, folder, worker)
        configmap_guard.before_change(cd, app, json.loads(record.read_bytes())['state'])
        with (folder / 'journal').open('a', encoding='ascii') as log:
            print(app, file=log, flush=True)
        audit(app, 'started', images=item['images'])
    elif action == 'check':
        desired = rendered_images(app, plan['commit']) if app in CONTAINER_POLICY else None
        baseline = json.loads(record.read_bytes())['state']
        state = verify(app, item['images'], desired=desired, baseline=baseline)
        if app == 'backend' and 'models' in baseline:
            old = baseline['models']
            for key in ('rec_model', 'conversion_model'):
                need(state['models'][key] == old[key], 'unplanned model change')
        if app in release.PENDING:
            audit(app, 'checkpoint-after', positions=json.loads((work / 'probe').read_bytes())['positions'])
        audit(app, 'verified', state=state)
    else:
        raise ValueError('unknown hook')


def apply(candidate, folder, revision, plan, *, gitops=None, on_preflight_failure=None):
    owner = folder.name
    selected, _ = deployment_policy.targets(plan)
    scopes = release_lock.scopes_for(selected)
    try:
        swap(scopes, '', owner)
    except release_lock.Busy as exc:
        audit('batch', 'lock-busy', scopes=scopes, reason=str(exc))
        raise policy_checks.Deferred('another deployment owns a required scope') from exc
    retained = set()
    unsafe_workers = set()
    preflight_failure = None
    try:
        audit('batch', 'locked', owner=owner, scopes=scopes)
        admission(owner, scopes)
        cd = sys.modules[__name__]
        if gitops is not None:
            return gitops()
        operator = plan.get('suspended_operator', {})
        records = {app: operator_cd.baseline(cd, app, item) for app, item in operator.items()}
        subprocess.run(['sh', str(HERE / 'deploy-image.sh'), '--release', str(candidate)],
                       check=True, env=dict(os.environ, CD_RECORD=str(folder)))
        for app, record in records.items():
            policy_checks.enforce(cd, plan, app=app)
            operator_cd.deploy(cd, folder, revision, {app: record})
    except BaseException as failure:
        if (folder/'gitops-attempt').exists():
            from gitops_main import Recovered
            if isinstance(failure, Recovered):
                raise
            retained.update(scopes)
            unsafe_workers = worker_drain.WORKERS.keys() & selected.keys()
            audit('batch', 'manual-recovery', reason='verify GitOps main and Argo CD before unlocking')
            raise RuntimeError('GitOps outcome requires review') from failure
        journal = folder / 'journal'
        deferred = isinstance(failure, policy_checks.Deferred) or (
            isinstance(failure, subprocess.CalledProcessError) and failure.returncode == 75)
        if deferred and not journal.exists():
            raise policy_checks.Deferred('activity detected before first change') from failure
        audit('batch', 'failed', reason=getattr(failure, 'category', type(failure).__name__))
        if on_preflight_failure is not None and isinstance(failure, Exception) and not journal.exists():
            preflight_failure = type(failure).__name__
        if journal.exists():
            retained.update(scopes)
            unsafe_workers = worker_drain.WORKERS.keys() & selected.keys()
            failed = []
            for app in reversed(journal.read_text().splitlines()):
                try:
                    record = json.loads((folder / (app + '.json')).read_bytes())
                    if app in operator_cd.ci.APPS:
                        operator_cd.synchronize(cd, app, record, owner, revision, recovering=True)
                    else:
                        restore(app, record, owner, folder, revision)
                except Exception as exc:
                    failed.append(app)
                    audit(app, 'manual-recovery', reason=str(exc) if type(exc) is RuntimeError else type(exc).__name__)
            retained = set(release_lock.scopes_for(failed))
            unsafe_workers.intersection_update(failed)
        if isinstance(failure, policy_checks.Deferred):
            raise RuntimeError('activity detected after deployment started') from failure
        raise
    finally:
        left_drained = worker_drain.cleanup(sys.modules[__name__], folder, unsafe_workers)
        retained.update(release_lock.scopes_for(left_drained))
        if retained:
            audit('batch', 'lock-retained', owner=owner, scopes=sorted(retained))
        clear = tuple(scope for scope in scopes if scope not in retained)
        if clear:
            swap(clear, owner, '')
        if left_drained:
            raise RuntimeError('worker drain cleanup requires manual recovery')
        # Only a confirmed, clean failure may release the pending ticket.
        # Any exception during drain cleanup or unlock skips this transition.
        if preflight_failure and not retained and on_preflight_failure is not None:
            on_preflight_failure(preflight_failure)


def check_direct_apps(plan):
    """Check all eligible dev apps before entering applying state or acquiring locks."""
    need('gitops_revision' not in plan, 'direct sync disabled for GitOps candidates')
    for name, item in plan['applications'].items():
        if item['action'] not in ('sync', 'guarded'):
            continue
        try:
            app = json.loads(remote('argocd', 'app', 'get', name, '-o', 'json'))
            release.validate_live(plan, name, app)
            base = None if name in SAFE else previous_revision(app)
        except (RuntimeError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            # Do not log SSH output, source overrides or arbitrary cluster data.
            audit(name, 'direct-preflight-blocked', reason=type(exc).__name__)
            raise RuntimeError('Check dev source, manual sync and revision for ' + name) from exc
        if base is not None:
            check_recovery(plan, [name], base)


def direct_preflight(folder, plan):
    cd = sys.modules[__name__]
    # Only approved runs can repair missing maps before observing service health.
    repair = os.getenv('CD_DISCORD_APPROVAL_ENABLED') == 'true'
    if repair:
        check_direct_apps(plan)
        configmap_recovery.preflight(cd, folder, plan)
    if policy_checks.enforce(cd, plan) == 'SKIP':
        audit('batch', 'nothing-to-deploy')
        return False
    if not repair:
        check_direct_apps(plan)
    return True


def review_pending(reason):
    import pending_cd
    pending_cd.preflight_failed(pending_cd.success.ROOT, pending_cd.success.OUT, int(time.time()))
    audit('batch', 'preflight-failed', reason=reason, state='review')


def main(candidate):
    need(os.getenv('CD_APPLY_ENABLED') == 'true', 'CD disabled')
    token = os.environ.pop('GITOPS_TOKEN', None)
    plan = json.loads(subprocess.check_output([sys.executable, str(HERE/'release.py'), candidate]))
    with tempfile.TemporaryDirectory() as path:
        folder = Path(path) / uuid.uuid4().hex
        folder.mkdir()
        audit('batch', 'candidate', revision=plan['commit'], owner=folder.name)
        if os.getenv('CD_GITOPS_ENABLED') == 'true':
            import gitops_main
            need(token and os.getenv('CD_SPARK_PROFILE') == 'spark-nov-full', 'invalid GitOps settings')
            return gitops_main.prepare(sys.modules[__name__], folder, plan, token)
        if not direct_preflight(folder, plan):
            return
        managed = os.getenv('CD_MANAGE_PENDING') == 'true'
        if managed:
            import pending_cd
            pending_cd.success.require_mount()
            pending_cd.begin(pending_cd.success.ROOT, pending_cd.success.OUT, int(time.time()), plan)
        apply(candidate, folder, plan['commit'], plan, on_preflight_failure=review_pending if managed else None)
        audit('batch', 'release-complete')


if __name__ == '__main__':
    try:
        if len(sys.argv) == 2:
            main(sys.argv[1])
        else:
            action, app, work = sys.argv[1:]
            hook(Path(os.environ['CD_RECORD']), action, app, Path(work))
    except policy_checks.Deferred as exc:
        audit('batch', 'deferred', reason=str(exc))
        sys.exit(75)
    except Exception as exc:
        reason = str(exc) if type(exc) is RuntimeError else getattr(exc, 'category', type(exc).__name__)
        audit('batch', 'error', reason=reason)
        sys.exit('Release failed: ' + reason)
