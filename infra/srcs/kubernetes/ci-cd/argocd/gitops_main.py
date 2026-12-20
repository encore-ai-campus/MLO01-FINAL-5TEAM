"""Opt-in GitOps writer. Only an approved, locked image plan can advance main."""
import json
import os
from pathlib import Path
import re
import subprocess
import time

import yaml

import deployment_policy
import discord_approval
import operator_cd
import pending_cd
import policy_checks
import release
import stream_guard
import worker_drain

URL = 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git'
PATHS = {'spark-nov-full': 'spark', 'feedback-bronze-1216': 'feedback'}
FILES = {'airflow': 'components.yaml', 'mlflow': 'components.yaml',
         'airflow-worker-release': 'worker-release.yaml', 'spark-nov-full': 'decision.yaml',
         'redis-recovery-watcher': 'recovery-watcher.yaml'}
IMAGE = re.compile(re.escape(release.images.REPO) + r':[a-z0-9.-]+@sha256:[a-f0-9]{64}')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def edit(path, service, target, operations, image):
    """Check the expected resource and slots, then prove no unrelated YAML value changed."""
    raw = path.read_text(encoding='utf8')
    docs = list(yaml.safe_load_all(raw))
    changes = {}
    if service in release.TEMPLATES:
        doc, = docs
        gen, = doc['configMapGenerator']
        require(gen['name'] == target['name'] and gen['files'] == ['job.yaml=job.yaml.txt']
                and gen['options']['disableNameSuffixHash'] is True, 'unexpected job template')
        literal, = gen['literals']
        require(literal.startswith('image='), 'missing release image')
        changes[literal[6:]] = image
        gen['literals'] = ['image=' + image]
    else:
        doc, = [d for d in docs if d['kind'] == target['kind'] and d['metadata']['name'] == target['name']]
        for op in operations:
            obj = doc
            *parts, key = op['path'].strip('/').split('/')
            for part in parts:
                obj = obj[int(part)] if isinstance(obj, list) else obj[part]
            if op['op'] == 'test':
                require(obj[key] == op['value'], 'container layout changed')
                continue
            require(op['op'] == 'replace' and key in ('image', 'value', 'gitCommit'), 'unexpected patch')
            old = obj[key]
            if key == 'gitCommit':
                require(re.fullmatch('[a-f0-9]{40}', old), 'invalid old worker commit')
            changes[old] = op['value']
            obj[key] = op['value']
    for old, new in changes.items():
        if new == image:
            require(IMAGE.fullmatch(old) and IMAGE.fullmatch(new), 'unpinned image')
        else:
            require(service == 'airflow-worker-release' and new in image, 'unexpected release field')
        raw = raw.replace(old, new)
    require(list(yaml.safe_load_all(raw)) == docs, 'unrelated manifest change')
    path.write_bytes(raw.encode())


def update(root, apps):
    files = set()
    for app, item in apps.items():
        directory = root / 'apps' / PATHS.get(app, app)
        require(directory.resolve() == directory and (directory/'kustomization.yaml').is_file(),
                'missing or redirected app')
        for service, image in item['images'].items():
            for target, ops in release.updates(service, image):
                filename = ('kustomization.yaml' if service in release.TEMPLATES
                            else FILES.get(target['name'], FILES.get(service, 'deployment.yaml')))
                path = directory / filename
                require(path.resolve() == path and path.is_file(), 'missing or redirected manifest')
                edit(path, service, target, ops, image)
                files.add(path.relative_to(root).as_posix())
    return sorted(files)


def git(repo, *args, token=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull)
    auth = []
    if token:
        env['GITOPS_SECRET'] = token
        auth = ['-c', 'credential.helper=', '-c',
                'credential.helper=!f() { if [ "$1" = get ]; then printf "username=x-access-token\\npassword=%s\\n" "$GITOPS_SECRET"; fi; }; f']
    return subprocess.run(['git', '-c', 'core.hooksPath=' + os.devnull, *auth, *args],
                          cwd=repo, env=env, check=True, capture_output=True, text=True,
                          timeout=120).stdout.strip()


def commit(repo, apps, revision):
    files = update(repo, apps)
    require(files, 'no image targets')
    git(repo, 'add', '--', *files)
    if git(repo, 'diff', '--cached', '--name-only'):
        git(repo, '-c', 'user.name=team5-ci', '-c', 'user.email=team5-ci@users.noreply.github.com',
            'commit', '-m', '[Deploy] ' + ', '.join(sorted(apps)) + ' from dev ' + revision)
    return git(repo, 'rev-parse', 'HEAD')


def authorize(plan):
    require(all(os.getenv(k) == 'true' for k in ('CD_GITOPS_ENABLED', 'CD_APPLY_ENABLED',
                'CD_DISCORD_APPROVAL_ENABLED', 'CD_MANAGE_PENDING', 'CD_RECHECK_ENABLED')),
            'GitOps requires approval and pending checks')
    out = discord_approval.OUT
    discord_approval.verify(out)
    require(discord_approval.load_request(out)[0] == plan, 'approval plan changed')
    try:
        pending_cd.verify(out, int(time.time()))
    except ValueError:
        if pending_cd.dev() != plan['commit']:
            raise policy_checks.Deferred('dev advanced; rebuild pending candidate')
        raise


def check_app(cd, app, revision, wait=False):
    deadline = time.monotonic() + (300 if wait else 0)
    while True:
        obj = json.loads(cd.remote('argocd', 'app', 'get', app, '--refresh', '-o', 'json'))
        spec, status = obj['spec'], obj['status']
        policy = spec.get('syncPolicy', {})
        auto = policy.get('automated')
        require(obj['metadata']['name'] == app and not obj['metadata'].get('deletionTimestamp')
                and spec['project'] == 'default' and not spec.get('sources')
                and spec['source'] == dict(repoURL=URL, targetRevision='main',
                                           path='apps/' + PATHS.get(app, app))
                and spec['destination'] == dict(server='https://kubernetes.default.svc', namespace='default')
                and isinstance(auto, dict) and auto.get('enabled') is not False
                and not auto.get('prune') and not auto.get('selfHeal')
                and 'FailOnSharedResource=true' in policy.get('syncOptions', []),
                'GitOps Application not ready for cutover: ' + app)
        if (status['sync']['revision'] == revision and status['sync']['status'] == 'Synced'
                and status['health']['status'] == 'Healthy' and not obj.get('operation')
                and not any(c['type'].endswith('Error') for c in status.get('conditions', []))):
            return
        if time.monotonic() >= deadline:
            if not wait:
                raise policy_checks.Deferred('GitOps base not synchronized: ' + app)
            raise RuntimeError('GitOps sync not confirmed: ' + app)
        time.sleep(5)


def stream(cd, app, revision, image, before=None):
    name, containers = release.WORKLOADS[app][0]
    docs = yaml.safe_load_all(cd.remote('argocd', 'app', 'manifests', app, '--revision', revision))
    desired, = [d for d in docs if d and d['kind'] == 'Deployment' and d['metadata']['name'] == name]
    maps = cd.get('configmap', 'pipeline-config', 'redis-consumer-run', 'nov-full-20261212-run',
                  'delta-storage', '--ignore-not-found')['items']
    probe = policy_checks.probe(cd, app, name, containers[0], script='stream_probe.py')
    run = app if app == 'feedback-bronze-1216' else os.environ['CD_STREAM_RUN_ID']
    stream_guard.check(app, desired, cd.get('deployment', name), {m['metadata']['name']: m for m in maps},
                       cd.get('jobs')['items'], probe, run, image, 'before' if before is None else 'after', before)
    return probe


def gate(cd, action, image):
    status = cd.kube('exec', '-i', 'deployment/airflow', '-c', 'scheduler', '--', 'python', '-B',
                     '-', action, image, body=(cd.HERE / 'retraining_guard.py').read_text(encoding='utf8')).strip()
    if action == 'begin' and status == 'BUSY':
        raise policy_checks.Deferred('training active')
    require(status == ('IDLE' if action == 'begin' else 'READY'), 'ML gate not confirmed')


def prepare(cd, folder, plan, token):
    authorize(plan)
    selected, _ = deployment_policy.targets(plan)
    apps = {a: item for a, item in plan['applications'].items() if a in selected}
    require(not plan.get('suspended_operator') and not plan.get('redeploy')
            and not plan.get('manual_manifests') and not (apps.keys() & {'spark', 'airflow-task-release'})
            and all(item['images'] for item in apps.values()), 'unsupported GitOps target or config-only release')
    require(not pending_cd.read(discord_approval.OUT / 'candidate.json')['manifests'],
            'separate manifest changes before image promotion')
    if not apps:
        cd.audit('batch', 'nothing-to-deploy')
        return
    repo = folder/'repo'
    git(folder, 'clone', '--no-tags', '--single-branch', '--branch', 'main', URL, 'repo', token=token)
    base = git(repo, 'rev-parse', 'HEAD')
    for app in apps:
        check_app(cd, app, base)
    # Web capacity checks must render GitOps main, never the dev source SHA.
    checks = dict(plan, commit=base)
    require(policy_checks.enforce(cd, checks) == 'ALLOW', 'policy did not allow promotion')
    revision = commit(repo, apps, plan['commit'])
    cd.audit('batch', 'gitops-plan', base=base, target=revision, source=plan['commit'])
    pending_cd.success.require_mount()
    pending_cd.begin(pending_cd.success.ROOT, pending_cd.success.OUT, int(time.time()), plan)

    def locked():
        publish(cd, folder, repo, token, apps, plan, checks, revision)

    cd.apply(None, folder, plan['commit'], plan, gitops=locked)
    cd.audit('batch', 'release-complete', gitops=revision)


def publish(cd, folder, repo, token, apps, plan, checks, revision):
    base = checks['commit']
    workers = worker_drain.WORKERS.keys() & apps.keys()
    baselines = {}
    models = None
    for app in apps:
        operator_cd.legacy_guard(cd, app)
        if app in workers:
            spec = policy_checks.rendered(cd, app, base)
            worker_drain.check_spec(spec)
            require(spec['template']['spec'].get('terminationGracePeriodSeconds', 0) >= 90,
                    'unsafe worker grace period')
        if app == 'backend':
            models = cd.verify(app, {})['models']
    if revision != base:
        for app in sorted(workers):
            worker_drain.wait(cd, folder, app)
        for app, item in apps.items():
            check_app(cd, app, base)
            if app in release.PENDING:
                baselines[app] = stream(cd, app, base, item['images'][app])
                if app != 'feedback-bronze-1216':
                    for other, previous in baselines.items():
                        if other not in (app, 'feedback-bronze-1216'):
                            stream_guard.same_input(previous, baselines[app])
        cd.admission(folder.name, cd.release_lock.scopes_for(apps))
        require(policy_checks.enforce(cd, checks) == 'ALLOW', 'policy changed')
        for app in sorted(workers):
            worker_drain.verify(cd, folder, app)
        authorize(plan)
        head = git(repo, 'ls-remote', '--exit-code', 'origin', 'refs/heads/main', token=token)
        if head.split() != [base, 'refs/heads/main']:
            raise policy_checks.Deferred('GitOps main advanced; recheck required')
        if 'airflow' in apps:
            ml = yaml.safe_load((repo/'apps/airflow/worker-release.yaml').read_bytes())['data']['image']
            release.images.image_commit('airflow', ml)
            gate(cd, 'begin', ml)
        # From this point even a transport failure may mean main advanced.
        (folder/'gitops-attempt').touch()
        cd.audit('batch', 'started', gitops=revision)
        git(repo, 'push', 'origin', 'HEAD:refs/heads/main', token=token)
        cd.audit('batch', 'gitops-published', gitops=revision)
    for app, item in apps.items():
        check_app(cd, app, revision, wait=True)
        if app == 'airflow' and revision != base:
            gate(cd, 'finish', ml)
        desired = cd.rendered_images(app, revision) if app in cd.CONTAINER_POLICY else None
        state = cd.verify(app, item['images'], desired=desired)
        if app == 'backend':
            require(all(state['models'][k] == models[k] for k in ('rec_model', 'conversion_model')),
                    'unplanned backend model change')
        if app in release.PENDING:
            stream(cd, app, revision, item['images'][app], baselines.get(app))
        cd.audit(app, 'verified', state=state, gitops=revision)
