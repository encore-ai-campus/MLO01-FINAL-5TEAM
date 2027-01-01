"""Opt-in GitOps writer. Only an approved, locked image plan can advance main."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import NamedTuple

import yaml

import configmap_guard
import configmap_recovery
import deployment_policy
import discord_approval
import external_refs
import job_guard
import operator_cd
import pending_cd
import dag_bundle
import pinned_inputs
import policy_checks
import live_guard
import release
import redis_handover
import redis_transition
import stream_guard
import worker_drain

URL = release.GITOPS_URL
PATHS = release.GITOPS_PATHS
FILES = {'airflow': 'components.yaml', 'mlflow': 'components.yaml',
         'airflow-worker-release': 'worker-release.yaml', 'spark-nov-full': 'decision.yaml',
         'redis-recovery-watcher': 'recovery-watcher.yaml'}
IMAGE = re.compile(re.escape(release.images.REPO) + r':[a-z0-9.-]+@sha256:[a-f0-9]{64}')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def daily_template(directory):
    path = directory / pinned_inputs.DAILY
    require(path.resolve() == path.absolute() and path.is_file(), 'missing daily template')
    try:
        return pinned_inputs.daily(path.read_text(encoding='utf8'))
    except ValueError as exc:
        raise RuntimeError('daily task template changed') from exc


def executor_ops(doc, service, operations):
    """Resolve only the executor binding. Preserve the plan's container and field guards."""
    if service not in release.EXECUTOR:
        return operations
    pos, name = release.EXECUTOR[service]
    driver = doc['spec']['template']['spec']['containers'][0]
    env = driver['env']
    indexes = [i for i, entry in enumerate(env) if entry['name'] == name]
    require(len(indexes) == 1, 'missing or duplicate executor image')
    index = indexes[0]
    require(env[index] == dict(name=name, value=driver['image']), 'executor image differs from driver')
    prefix = '/spec/template/spec/containers/0/env/'
    old = f'{prefix}{pos}/'
    return [dict(op, path=op['path'].replace(old, f'{prefix}{index}/')) for op in operations]


def edit(path, service, target, operations, image):
    """Check the expected resource and slots, then prove no unrelated YAML value changed."""
    raw = path.read_text(encoding='utf8')
    docs = list(yaml.safe_load_all(raw))
    changes = {}
    if service in release.TEMPLATES:
        doc, = docs
        gen, = doc['configMapGenerator']
        daily = service == 'airflow-task-release'
        file = 'daily-task.yaml=pod-template.yaml.txt' if daily else 'job.yaml=job.yaml.txt'
        require(gen['name'] == target['name'] and gen['files'] == [file]
                and gen['options']['disableNameSuffixHash'] is True, 'unexpected job template')
        literal, = gen['literals']
        require(literal.startswith('image='), 'missing release image')
        if daily:
            pattern = re.escape(release.images.REPO) + r':airflow-task-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}'
            require(all(re.fullmatch(pattern, ref) for ref in (literal[6:], image)), 'invalid task image')
            daily_template(path.parent)
            selector = {'kind': 'ConfigMap', 'name': 'airflow-task-release'}
            require(doc['replacements'] == [{
                'source': dict(selector, fieldPath='data.image'),
                'targets': [{'select': selector, 'fieldPaths': [
                    r'data.daily-task\.yaml.spec.containers.[name=base].image']}]
            }] and set(doc) == {'apiVersion', 'kind', 'configMapGenerator', 'replacements'}
                and set(gen) == {'files', 'name', 'literals', 'options'}
                and gen['options'] == {'disableNameSuffixHash': True}
                and doc['kind'] == 'Kustomization' and doc['apiVersion'] == 'kustomize.config.k8s.io/v1beta1',
                'daily task template changed')
        changes[literal[6:]] = image
        gen['literals'] = ['image=' + image]
    else:
        doc, = [d for d in docs if d['kind'] == target['kind'] and d['metadata']['name'] == target['name']]
        for op in executor_ops(doc, service, operations):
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
        if item.get('dags'):
            require(app == 'airflow', 'unexpected DAG application')
            dag_bundle.promote(release.K8S/'airflow/dags', directory/'dags', item['dags'])
            files.update('apps/airflow/dags/' + n for n in dag_bundle.NAMES)
        overlay = redis_transition.prepare(directory, item['images'][app]) if app == 'redis-consumer' else None
        for service, image in item['images'].items():
            for target, ops in release.updates(service, image):
                filename = ('kustomization.yaml' if service in release.TEMPLATES
                            else FILES.get(target['name'], FILES.get(service, 'deployment.yaml')))
                path = directory / filename
                require(path.resolve() == path and path.is_file(), 'missing or redirected manifest')
                edit(path, service, target, ops, image)
                files.add(path.relative_to(root).as_posix())
        if overlay:
            require(redis_transition.legacy_patch(overlay), 'Redis transition overlay changed')
            prefix, marker, _ = overlay.read_text(encoding='utf8').partition('\npatches:\n')
            require(marker, 'missing Redis transition patch')
            overlay.write_bytes((prefix + '\n').encode())
            files.add(overlay.relative_to(root).as_posix())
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
    require(discord_approval.verify(out) == plan, 'approval plan changed')
    try:
        pending_cd.verify(out, int(time.time()))
    except ValueError:
        if pending_cd.dev() != plan['commit']:
            raise policy_checks.Deferred('dev advanced; rebuild pending candidate')
        raise


def check_app(cd, app, revision, wait=False, *, recovering_from=None):
    deadline = time.monotonic() + (300 if wait else 0)
    refresh = ('--refresh',) if wait or recovering_from is not None else ()
    while True:
        # An initial check can encounter an app still following dev with automatic pruning.
        obj = json.loads(cd.remote('argocd', 'app', 'get', app, *refresh, '-o', 'json'))
        status = obj['status']
        try:
            release.gitops_source(obj, app)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        identity = obj['metadata']['uid']
        if recovering_from is not None:
            require(status["sync"]["revision"] in (revision, recovering_from), "unexpected Argo revision")
            require(not obj.get('operation') and
                    status.get('operationState', {}).get('phase') not in ('Running', 'Terminating'),
                    'Argo CD operation still running')
            return identity
        if (status.get('operationState', {}).get('phase') not in ('Running', 'Terminating')
                and status['sync']['revision'] == revision and status['sync']['status'] == 'Synced'
                and status['health']['status'] == 'Healthy' and not obj.get('operation')
                and not any(c['type'].endswith('Error') for c in status.get('conditions', []))):
            return identity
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
    expected = image if app == 'redis-consumer' and before is not None else None
    if app == 'redis-consumer':
        redis_handover.running(cd, policy_checks.probe, expected)
    probe = policy_checks.stream_state(cd, app, name, containers[0], expected_image=expected)
    live = cd.get('deployment', name)
    run = policy_checks.stream_run(cd, app, live, probe)
    if app == 'redis-consumer':
        require(external_refs.replay_marker(desired) == external_refs.replay_marker(live),
                'image promotion cannot change the replay marker')
    jobs = job_guard.blocking(cd.get('jobs'), get=cd.get)
    if jobs and before is None:
        raise policy_checks.Deferred('protected Job before stream promotion')
    stream_guard.check(app, desired, live, {m['metadata']['name']: m for m in maps},
                       jobs, probe, run, image, 'before' if before is None else 'after', before)
    return probe


def gate(cd, action, image, *owner):
    status = cd.kube('exec', '-i', 'deployment/airflow', '-c', 'scheduler', '--', 'python', '-B',
                     '-', action, image, *owner, body=(cd.HERE / 'retraining_guard.py').read_text(encoding='utf8')).strip()
    if action == 'begin' and status == 'BUSY':
        raise policy_checks.Deferred('training active')
    require(status == ('IDLE' if action == 'begin' else 'READY'), 'ML gate not confirmed')


def check_projection(cd, app, state, repo):
    """ConfigMap sync may precede the scheduler volume update."""
    if app != 'airflow-task-release':
        return
    source = daily_template(repo / 'apps' / app)
    expected = yaml.safe_load(source.replace('__TASK_IMAGE__', state['template']))
    for attempt in range(37):
        raw = cd.kube('exec', 'deployment/airflow', '-c', 'scheduler', '--',
                      'cat', '/opt/airflow/executor/daily-task.yaml')
        if yaml.safe_load(raw) == expected:
            return
        if attempt < 36:
            time.sleep(5)
    raise RuntimeError('daily task template not projected')


def check_dags(cd, expected, *, tentative=False):
    """Wait for the actual mounted files, including when only a ConfigMap changed."""
    script = ("import hashlib,json,pathlib,sys; print(json.dumps({n:hashlib.sha256("
              "(pathlib.Path('/opt/team-dags')/n).read_bytes()).hexdigest() for n in sys.argv[1:]}))")
    for attempt in range(37):
        if all(json.loads(cd.kube('exec', 'deployment/airflow', '-c', container, '--',
                                  'python', '-c', script, *dag_bundle.NAMES)) == expected
               for container in ('dag-processor', 'scheduler')):
            cd.audit('airflow', 'dag-probe' if tentative else 'dag-projection', hashes=expected)
            return
        if attempt < 36:
            time.sleep(5)
    raise RuntimeError('Airflow DAG projection mismatch')


unit = deployment_policy.unit


def readiness(cd, plan, group, observations):
    scope = dict(plan, applications=group)
    try:
        report = deployment_policy.evaluate(scope, observations)
        for name, item in report['services'].items():
            cd.audit(name, 'policy', phase='selection', **item)
        if report['decision'] != 'ALLOW':
            return report['decision'], 'policy'
        for app in group:
            check_app(cd, app, plan['gitops_revision'])
        cd.require_recovery(group, plan['commit'], plan['gitops_revision'])
        for app in group:
            cd.validate_probe(app)
        if 'redis-consumer' in group:
            redis_handover.running(cd, policy_checks.probe)
    except policy_checks.Deferred:
        return 'WAIT', 'argo-sync'
    except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        return readiness_failure(exc)
    return 'ALLOW', 'ready'


def readiness_failure(exc):
    if str(exc).startswith('missing recovery compatibility:'):
        return 'BLOCK', 'recovery-pair'
    reason = getattr(exc, 'category', 'preflight')
    if reason == 'ssh-transport' or isinstance(exc, subprocess.TimeoutExpired):
        return 'WAIT', 'ssh-transport'
    return 'BLOCK', reason


class PreflightBlocked(RuntimeError):
    """Every target was held and at least one needs a human decision."""


def select_ready(cd, plan, apps):
    selected, _ = deployment_policy.targets(plan)
    observations = policy_checks.observe(cd, plan, selected)
    groups = {}
    for app, item in apps.items():
        key = unit(app)
        groups.setdefault(key, {})[app] = item
    held = {}
    for group in groups.values():
        decision, reason = readiness(cd, plan, group, observations)
        if decision != 'ALLOW':
            for app in group:
                held[app] = decision
                cd.audit(app, 'service-held', decision=decision, reason=reason)
    ready = {name: item for name, item in apps.items() if name not in held}
    if not ready:
        if 'BLOCK' in held.values():
            raise PreflightBlocked('no eligible service passed preflight')
        raise policy_checks.Deferred('all services waiting')
    if held:
        cd.audit('batch', 'service-scope', plan_hash=pending_cd.digest(plan),
                 released=sorted(ready), held=held)
    return ready


def require_scope(original, plan, apps):
    """Only removal of whole applications is allowed after approval."""
    allowed = original['applications']
    require(plan['applications'] == apps and dict(plan, applications=allowed) == original
            and all(app in allowed and item == allowed[app] for app, item in apps.items()),
            'unapproved service change')


def screen_targets(cd, plan, apps):
    """Classify only read-only checks, before any repair, lock, drain or Git write."""
    if os.getenv('CD_MANAGE_PENDING') != 'true':
        for app in apps:
            check_app(cd, app, plan['gitops_revision'])
        return apps
    try:
        if len(apps) > 1:
            return select_ready(cd, plan, apps)
        app, = apps
        check_app(cd, app, plan['gitops_revision'])
        cd.validate_probe(app)
        return apps
    except policy_checks.Deferred:
        raise
    except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        screening_result(cd, plan, apps, exc)
        raise


def screening_result(cd, plan, apps, exc):
    decision, reason = readiness_failure(exc)
    if len(apps) == 1:
        cd.audit(next(iter(apps)), 'service-held', decision=decision, reason=reason)
    if decision == 'WAIT':
        raise policy_checks.Deferred(reason) from exc
    if isinstance(exc, PreflightBlocked) or reason in ('ssh-denied-or-probe-failed', 'remote-command-failed'):
        pending_cd.hold_screening(plan, reason)


def prepare(cd, folder, plan, token):
    authorize(plan)
    selected, _ = deployment_policy.targets(plan)
    apps = {a: item for a, item in plan['applications'].items() if a in selected}
    require(not plan.get('suspended_operator') and not plan.get('redeploy')
            and not plan.get('manual_manifests') and 'spark' not in apps
            and all(item['images'] or (app == 'airflow' and item.get('dags')) for app, item in apps.items()), 'unsupported GitOps target or config-only release')
    candidate = pending_cd.read(discord_approval.OUT / 'candidate.json')
    expected = candidate.get('gitops_revision')
    require(isinstance(expected, str) and re.fullmatch('[a-f0-9]{40}', expected)
            and expected == plan.get('gitops_revision'),
            'missing or invalid CI GitOps baseline')
    dags = plan['applications'].get('airflow', {}).get('dags')
    require(candidate.get('dags') == dags and candidate['manifests'] == (['airflow'] if dags else []),
            'separate manifest changes before image promotion')
    if not apps:
        cd.audit('batch', 'nothing-to-deploy')
        return
    repo = folder/'repo'
    git(folder, 'clone', '--no-tags', '--single-branch', '--branch', 'main', URL, 'repo', token=token)
    base = git(repo, 'rev-parse', 'HEAD')
    if expected != base:
        cd.audit('batch', 'gitops-baseline-changed', expected=expected, actual=base)
        raise policy_checks.Deferred('GitOps main changed since CI; revalidate candidate')
    approved = plan
    apps = screen_targets(cd, approved, apps)
    plan = dict(approved, applications=apps)
    # Stage only in the disposable clone. No new main revision means no rollback.
    revision = commit(repo, apps, plan['commit'])
    if revision != base:
        cd.check_recovery(approved, apps, base)

    def authorize_scope():
        authorize(approved)
        require_scope(approved, plan, apps)

    require_scope(approved, plan, apps)
    configmap_recovery.preflight(cd, folder, approved, authorize=authorize_scope, only=frozenset(apps))
    require(policy_checks.enforce(cd, plan) == 'ALLOW', 'policy did not allow promotion')
    cd.audit('batch', 'gitops-plan', base=base, target=revision, source=plan['commit'])
    pending_cd.success.require_mount()
    pending_cd.begin(pending_cd.success.ROOT, pending_cd.success.OUT, int(time.time()), approved)

    def locked():
        return promote(cd, Promotion(folder, repo, token, apps, plan, revision), approved=approved)

    try:
        final = cd.apply(None, folder, plan['commit'], plan, gitops=locked,
                         on_preflight_failure=cd.review_pending)
    except Recovered:
        # Only after worker cleanup and lock release. Preserve the failed request for review.
        pending_cd.recovered(pending_cd.success.ROOT, pending_cd.success.OUT, int(time.time()))
        raise
    cd.audit('batch', 'release-complete', gitops=final or revision)


class Recovered(RuntimeError):
    """The attempted release failed; the previous Git tree and runtime were verified."""


def revert_commit(repo, base, failed, *, subset=None):
    """Append a child of the failed commit, without resetting any branch or forcing a push."""
    require(git(repo, 'rev-parse', 'HEAD') == failed
            and git(repo, 'rev-list', '--parents', '-n', '1', failed) == f'{failed} {base}',
            'unexpected GitOps ancestry')
    tree = git(repo, 'rev-parse', base + '^{tree}')
    if subset:
        paths = ['apps/' + PATHS.get(app, app) for app in sorted(subset)]
        require(set(subset) <= deployment_policy.IMAGE_APPS, 'unknown recovery path')
        require(not git(repo, 'diff', '--cached', '--name-only'), 'unexpected staged files')
        git(repo, 'restore', '--source=' + base, '--staged', '--', *paths)
        tree = git(repo, 'write-tree')
        require(not git(repo, 'diff', '--name-only', base, tree, '--', *paths),
                'recovery tree differs from baseline')
        changed = git(repo, 'diff', '--name-only', failed, tree).splitlines()
        require(changed and all(path.startswith(tuple(p + '/' for p in paths)) for path in changed),
                'recovery touched another service')
    target = ', '.join(sorted(subset)) if subset else 'all'
    return git(repo, '-c', 'user.name=team5-ci', '-c', 'user.email=team5-ci@users.noreply.github.com',
               'commit-tree', tree, '-p', failed, '-m', f'[Rollback] Restore {target} from {base} after {failed}')


def verify_recovered_stream(cd, app, folder):
    if app == live_guard.APP:
        live_guard.recovery(cd, policy_checks.probe, folder)
    if app in release.PENDING:
        operator_cd.legacy_guard(cd, app)
        cd.stream_proof(app, folder)
        if app == 'redis-consumer':
            redis_handover.running(cd, policy_checks.probe)


def idle_templates(cd, apps, plan):
    """Called inside the release locks. A missing run ID never implies idle."""
    jobs = external_refs.JOBS.intersection(apps)
    if not jobs or plan.get('kind') == 'config-release':
        return False
    for app in sorted(jobs):
        item = apps[app]
        require(item == plan['applications'][app] and item.get('template_only') is True
                and item.get('action') == 'sync' and set(item['images']) == {app}
                and not item.get('dags'), 'expected image-only Job template')
        require(policy_checks.enforce(cd, plan, app=app) == 'ALLOW', 'template not idle')
    cd.audit('batch', 'idle-templates', targets=sorted(jobs))
    return True


def restore(cd, folder, repo, token, apps, plan, base, revision, prior, identities, ml):
    """Restore a single promotion as one unit, or keep every lock for inspection."""
    scopes = cd.release_lock.scopes_for(apps)
    cd.admission(folder.name, scopes)
    cd.require_recovery(apps, recovery_source(plan), base)
    for app in apps:
        if app in worker_drain.WORKERS:
            worker_drain.wait(cd, folder, app)
    jobs = external_refs.JobTarget(templates_only=idle_templates(cd, apps, plan))
    recheck_code = external_refs.guard(cd, repo, apps, base, base, jobs=jobs)
    require(set(apps) <= prior.keys() == identities.keys(), 'missing recovery baseline')
    rollback = revert_commit(repo, base, revision, subset=apps if set(apps) < prior.keys() else None)
    cd.admission(folder.name, scopes)
    for app in apps:
        identity = check_app(cd, app, revision, recovering_from=base)
        require(identities[app] == identity, 'application replaced during release')
        if app in worker_drain.WORKERS:
            worker_drain.verify(cd, folder, app)
        if app == live_guard.APP:
            live_guard.recovery(cd, policy_checks.probe, folder)
        if app in release.PENDING:
            operator_cd.legacy_guard(cd, app)
            cd.stream_proof(app, folder)
        if app == 'airflow':
            marker = cd.kube('exec', 'deployment/airflow', '-c', 'scheduler', '--', 'cat',
                             '/opt/airflow/shared/.ml-image-release')
            require(marker == ml, 'training gate changed')
        if app in ('airflow', 'mlflow', 'replay', 'day-close', 'airflow-task-release'):
            policy_checks.enforce(cd, plan, app=app)
    head = git(repo, 'ls-remote', '--exit-code', 'origin', 'refs/heads/main', token=token)
    require(head.split() == [revision, 'refs/heads/main'], 'GitOps main changed after deployment')
    git(repo, 'push', 'origin', rollback + ':refs/heads/main', token=token)
    cd.audit('batch', 'gitops-revert', previous=base, failed=revision, gitops=rollback)
    for app in apps:
        require(check_app(cd, app, rollback, wait=True) == identities[app], 'restored application changed')
        desired = cd.rendered_images(app, rollback) if app in cd.CONTAINER_POLICY or app == 'mlflow' else None
        state = cd.verify(app, {}, prior[app], desired=desired)
        check_projection(cd, app, state, repo)
        if apps[app].get('dags'):
            import hashlib
            check_dags(cd, {n: hashlib.sha256(subprocess.check_output(
                ['git', 'show', base + ':apps/airflow/dags/' + n], cwd=repo).replace(b'\r\n', b'\n')).hexdigest()
                            for n in dag_bundle.NAMES})
        require(state == prior[app], 'recovery differs from original')
        verify_recovered_stream(cd, app, folder)
        cd.audit(app, 'recovery-checked', gitops=rollback)
    head = git(repo, 'ls-remote', '--exit-code', 'origin', 'refs/heads/main', token=token)
    require(head.split() == [rollback, 'refs/heads/main'], 'concurrent change during rollback')
    recheck_code()
    if ml:
        gate(cd, 'finish', prior['airflow']['training'], ml)
    for app in apps:
        cd.audit(app, 'restored', revision=rollback, previous=base, state=prior[app])
    cd.audit('batch', 'gitops-restored', gitops=rollback)
    return rollback


class ReleaseBaseline(NamedTuple):
    prior: dict
    identities: dict
    streams: dict


def capture_baseline(cd, repo, apps, base, workers):
    prior, identities = {}, {}
    for app in apps:
        operator_cd.legacy_guard(cd, app)
        if app in workers:
            spec = policy_checks.rendered(cd, app, base)
            worker_drain.check_spec(spec)
            require(spec['template']['spec'].get('terminationGracePeriodSeconds', 0) >= 90,
                    'unsafe worker grace period')
        identities[app] = check_app(cd, app, base)
        desired = cd.rendered_images(app, base) if app in cd.CONTAINER_POLICY or app == 'mlflow' else None
        prior[app] = cd.capture_recovery(app, desired=desired)
        check_projection(cd, app, prior[app], repo)
        cd.audit(app, 'baseline', revision=base, state=prior[app])
    return ReleaseBaseline(prior, identities, {})


def record_stream_baseline(folder, app, state, baselines):
    baselines[app] = state
    (folder / (app + '.baseline')).write_text(json.dumps(baselines[app]), encoding='utf8')
    if app != 'feedback-bronze-1216':
        for other, previous in baselines.items():
            if other not in (app, 'feedback-bronze-1216', live_guard.APP):
                stream_guard.same_input(previous, baselines[app])


def check_release_window(cd, folder, apps, plan, baseline):
    base = plan['gitops_revision']
    workers = worker_drain.WORKERS.keys() & apps.keys()
    identities, baselines = baseline.identities, baseline.streams
    for app in sorted(workers):
        worker_drain.wait(cd, folder, app)
    for app, item in apps.items():
        require(check_app(cd, app, base) == identities[app], 'application changed before release')
        if app == live_guard.APP:
            baselines[app] = live_guard.verify(cd, policy_checks.probe)
            (folder / (app + '.baseline')).write_text(json.dumps(baselines[app]), encoding='utf8')
        if app in release.PENDING:
            state = stream(cd, app, base, item['images'][app])
            record_stream_baseline(folder, app, state, baselines)
    cd.admission(folder.name, cd.release_lock.scopes_for(apps))
    require(policy_checks.enforce(cd, plan) == 'ALLOW', 'policy changed')
    for app in sorted(workers):
        worker_drain.verify(cd, folder, app)


def begin_gate(cd, folder, repo, apps):
    ml = None
    if 'airflow' in apps:
        ml = yaml.safe_load((repo/'apps/airflow/worker-release.yaml').read_bytes())['data']['image']
        release.images.image_commit('airflow', ml)
    # A lost gate response can mean the scheduler is already locked.
    attempt = folder/'gitops-attempt'
    attempt.touch(exist_ok=False)
    if ml:
        try:
            gate(cd, 'begin', ml)
        except policy_checks.Deferred:
            # BUSY confirms that the scheduler removed its gate.
            attempt.unlink()
            raise
    return ml


def verify_release(cd, repo, apps, revision, baseline):
    for app, state in verified_states(cd, repo, apps, revision, baseline):
        confirm(cd, app, apps[app], state, revision)


def confirm(cd, app, item, state, revision):
    if item.get('dags'):
        cd.audit(app, 'dag-projection', hashes=item['dags'])
    cd.audit(app, 'verified', state=state, gitops=revision)


def verified_states(cd, repo, apps, revision, baseline):
    prior, identities, baselines = baseline
    for app, item in apps.items():
        require(check_app(cd, app, revision, wait=True) == identities[app], 'application changed during release')
        desired = cd.rendered_images(app, revision) if app in cd.CONTAINER_POLICY or app == 'mlflow' else None
        state = cd.verify(app, item['images'], desired=desired, baseline=prior[app])
        check_projection(cd, app, state, repo)
        if item.get('dags'):
            check_dags(cd, item['dags'], tentative=True)
        if app == 'backend' and 'models' in prior[app]:
            require(all(state['models'][k] == prior[app]['models'][k] for k in ('rec_model', 'conversion_model')),
                    'unplanned backend model change')
        if app in release.PENDING:
            stream(cd, app, revision, item['images'][app], baselines.get(app))
        if app == live_guard.APP:
            live_guard.verify(cd, policy_checks.probe, baselines[app])
        cd.audit(app, 'service-checked', gitops=revision)
        yield app, state


def recovery_source(plan):
    return plan['proposal'] if plan.get('kind') == 'config-release' else plan['commit']


class Promotion(NamedTuple):
    folder: Path
    repo: Path
    token: str
    apps: dict
    plan: dict
    revision: str

    def __repr__(self):
        return 'Promotion(redacted)'


def publish(cd, folder, repo, token, apps, plan, revision, *, config_guard=None):
    return promote(cd, Promotion(folder, repo, token, apps, plan, revision), config_guard=config_guard)


def before_publish(cd, apps, prior, baseline):
    for app in apps:
        configmap_guard.before_change(cd, app, prior[app])
    if live_guard.APP in apps:
        live_guard.verify(cd, policy_checks.probe, baseline.streams[live_guard.APP])


def promote(cd, context, *, config_guard=None, approved=None):
    folder, repo, token, apps, plan, revision = context
    base = plan['gitops_revision']
    if revision != base:
        cd.require_recovery(apps, recovery_source(plan), base)
    workers = worker_drain.WORKERS.keys() & apps.keys()
    baseline = capture_baseline(cd, repo, apps, base, workers)
    prior = baseline.prior
    ml = None
    if revision != base or live_guard.APP in apps:
        check_release_window(cd, folder, apps, plan, baseline)
    jobs = external_refs.JobTarget(day_image=apps.get('day-close', {}).get('images', {}).get('day-close'),
                                   templates_only=not config_guard and idle_templates(cd, apps, plan))
    recheck_code = external_refs.guard(cd, repo, apps, base, plan['proposal'] if config_guard else base, jobs=jobs)
    if config_guard:
        config_guard()
    else:
        original = approved if approved is not None else plan
        authorize(original)
        require_scope(original, plan, apps)
    head = git(repo, 'ls-remote', '--exit-code', 'origin', 'refs/heads/main', token=token)
    if head.split() != [base, 'refs/heads/main']:
        cd.audit('batch', 'gitops-baseline-changed', expected=base)
        raise policy_checks.Deferred('GitOps main advanced; recheck required')
    if revision != base:
        before_publish(cd, apps, prior, baseline)
        ml = begin_gate(cd, folder, repo, apps)
        for app in apps:
            cd.audit(app, 'started', gitops=revision, images=apps[app]['images'])
        git(repo, 'push', 'origin', 'HEAD:refs/heads/main', token=token)
        cd.audit('batch', 'gitops-published', gitops=revision)
    return verify_promotion(cd, context, baseline, (ml, recheck_code), approved is not None)


def verify_targets(cd, context, baseline, independent):
    _, repo, _, apps, _, revision = context
    if independent and len({unit(a) for a in apps}) > 1:
        failed = verify_units(cd, repo, apps, revision, baseline)
    else:
        verify_release(cd, repo, apps, revision, baseline)
        failed = {}
    if len(failed) == len(apps):
        raise RuntimeError('all release units failed')
    return failed


def verify_promotion(cd, context, baseline, checks, independent):
    _, repo, token, _, plan, revision = context
    base = plan['gitops_revision']
    ml, recheck_code = checks
    try:
        failed = verify_targets(cd, context, baseline, independent and revision != base)
        if not failed:
            recheck_code()
        if revision != base:
            head = git(repo, 'ls-remote', '--exit-code', 'origin', 'refs/heads/main', token=token)
            require(head.split() == [revision, 'refs/heads/main'], 'GitOps main changed before confirmation')
        if ml and not failed:
            gate(cd, 'finish', ml)
    except Exception as failure:
        if revision == base:
            raise
        restore_all(cd, context, baseline, ml, failure)
    if failed:
        try:
            return isolate(cd, context, baseline, failed, (ml, recheck_code))
        except Exception as exc:
            # The recovery push may already have completed. Never issue a second revert.
            for app in context.apps:
                cd.audit(app, 'manual-recovery', reason=type(exc).__name__)
            raise
    return revision


def restore_all(cd, context, baseline, ml, failure):
    folder, repo, token, apps, plan, revision = context
    base = plan['gitops_revision']
    cd.audit('batch', 'failed', reason=type(failure).__name__, gitops=revision)
    try:
        restore(cd, folder, repo, token, apps, plan, base, revision, baseline.prior, baseline.identities, ml)
    except Exception as recovery:
        for app in apps:
            cd.audit(app, 'manual-recovery', reason=type(recovery).__name__)
        raise
    raise Recovered('GitOps release failed; previous version verified') from failure


def verify_units(cd, repo, apps, revision, baseline):
    failed, results = set(), {}
    for app, item in apps.items():
        try:
            results.update(verified_states(cd, repo, {app: item}, revision, baseline))
        except Exception as exc:
            cd.audit(app, 'verification-failed', reason=type(exc).__name__)
            failed.add(unit(app))
    if not failed:
        # Promote the observations only after every application has passed.
        for app, state in results.items():
            confirm(cd, app, apps[app], state, revision)
    return {a: item for a, item in apps.items() if unit(a) in failed}


def isolate(cd, context, baseline, failed, checks):
    folder, repo, token, apps, plan, revision = context
    ml, recheck = checks
    kept = {a: item for a, item in apps.items() if a not in failed}
    rollback = restore(cd, folder, repo, token, failed, plan, plan['gitops_revision'], revision,
                       baseline.prior, baseline.identities, ml if 'airflow' in failed else None)
    cd.admission(folder.name, cd.release_lock.scopes_for(apps))
    verify_release(cd, repo, kept, rollback, baseline)
    recheck()
    head = git(repo, 'ls-remote', '--exit-code', 'origin', 'refs/heads/main', token=token)
    require(head.split() == [rollback, 'refs/heads/main'], 'main advanced during partial recovery')
    if ml and 'airflow' in kept:
        gate(cd, 'finish', ml)
    cd.audit('batch', 'service-recovery', restored=sorted(failed), kept=sorted(kept), gitops=rollback)
    return rollback
