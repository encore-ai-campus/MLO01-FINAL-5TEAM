"""Reconcile a failed preflight with an independently observed manual GitOps release."""
import subprocess

import yaml

import pending_cd as pending
import success
from success import require

SUPPORTED = {'frontend', 'backend', 'cart-worker', 'replay', 'day-close',
             'airflow-task-release', 'feedback-bronze-1216', 'redis-consumer'}


def targets(record):
    candidate = pending.validate(record)
    require(record['state'] == 'review' and record.get('last_reason') == 'preflight-failed'
            and candidate.get('gitops_revision') and not record.get('approval'),
            'Only unapproved preflight failures may be reconciled')
    require(not record.get('seed') and not record.get('waiting'), 'Newer work requires separate review')
    return record.get('required', dict(images={r: v['targets'] for r, v in candidate['images'].items()},
                                       manifests=candidate['manifests']))


def remaining(record, verified):
    scope = targets(record)
    images = {r: sorted(set(names) - verified) for r, names in scope['images'].items()}
    return dict(images={k: v for k, v in images.items() if v}, manifests=scope['manifests'])


def evidence(target, row, revision):
    import baseline
    if target in ('redis-consumer', 'feedback-bronze-1216'):
        import policy_checks
        facts = policy_checks.streaming(baseline.rollout, target)
        require(set(facts) == {'matching_run', 'writer_topology_ok', 'checkpoint_valid',
                               'batches_committed', 'caught_up'} and all(v is True for v in facts.values()), 'stream not verified')
    if target != 'redis-consumer':
        return baseline.verify(target, row, revision)
    cd = baseline.rollout
    uid = baseline.gitops_main.check_app(cd, target, revision)
    docs = cd.remote('argocd', 'app', 'manifests', target, '--revision', revision)
    deps = {d['metadata']['name']: d for d in yaml.safe_load_all(docs) if d and d['kind'] == 'Deployment'}
    observed = {}
    for name in (target, 'redis-recovery-watcher'):
        desired = {c['name']: c['image'] for c in cd.containers(deps[name]['spec']['template']['spec'])}
        images, _, _ = cd.inspect_deploy(name, target, row['image'],
                                         desired=desired if name == target else None, probe=False)
        require(desired == images, 'Redis deployment drift')
        observed[name] = images
    require(success.observed(target, observed) == row['image'], 'Redis digest mismatch')
    require(uid and uid == baseline.gitops_main.check_app(cd, target, revision), 'Redis application changed')
    return uid


def inspect_one(target, row, context):
    import baseline
    ci = context['ci']
    require(target in context['allowed'] and target not in ci.get('unpublished', {}), 'out of scope')
    actual = ci['services'][target]
    require(all(actual.get(k) == v for k, v in row.items()) and actual['build'] == context['build'],
            'CI publication changed')
    require(baseline.ancestor(row['commit'], context['head']), 'not in dev')
    uid = evidence(target, row, context['revision'])
    return dict(row, baseline=dict(source='manual-observation', ci_build=actual['build'],
                                   gitops_revision=context['revision'], app_uid=uid))


def inventory(record, context):
    scope = targets(record)
    wanted = {t for names in scope['images'].values() for t in names}
    entries, skipped = {}, {}
    for name, row in success.published(record['candidate']).items():
        if name not in wanted:
            continue
        try:
            entries[name] = inspect_one(name, row, context)
        except (ValueError, KeyError, RuntimeError, subprocess.SubprocessError, yaml.YAMLError):
            skipped[name] = 'unverified'
    return entries, skipped


def record_verified(cd_root, record, result, build):
    path = cd_root / pending.PENDING
    require(pending.read(path) == record, 'Pending work changed')
    require(pending.digest(success.read(cd_root / 'success.json', 'cd')) == result['cd_hash'], 'CD changed')
    pending.atomic_write(cd_root / f'manual-{build}.json', dict(previous=record, plan=result))
    success.update(cd_root, 'cd', build, result['services'])
    # Never retire intent before the receipt has been durably replaced.
    require(pending.read(path) == record, 'Pending work changed')
    rest = result['remaining']
    if any(rest.values()):
        pending.atomic_write(path, dict(record, required=rest, rebuild_only=True))
    else:
        path.unlink()


def confirm(ci_root, cd_root, record, result, build):
    # Keep the read lock off the CI ledger during slow Argo observations.
    with (ci_root / '.lock').open('rb') as shared:
        if pending.os.name == 'posix':
            import fcntl
            fcntl.flock(shared, fcntl.LOCK_SH | fcntl.LOCK_NB)
        else:
            import msvcrt
            msvcrt.locking(shared.fileno(), msvcrt.LK_NBRLCK, 1)
        ci = success.read(ci_root / 'success.json', 'ci')
        require(pending.digest(ci) == result['ci_hash'], 'CI changed')
        record_verified(cd_root, record, result, build)


def reconcile(ci_root, cd_root, mode, build, refs):
    head, main_ref = refs
    record = pending.read(cd_root / pending.PENDING)
    ci = success.read(ci_root / 'success.json', 'ci')
    revision = main_ref()
    allowed = SUPPORTED & pending.allowed_targets()
    context = dict(ci=ci, build=record['source_build'], revision=revision, head=head, allowed=allowed)
    entries, skipped = inventory(record, context)
    result = dict(dev=head, gitops=revision, ci_hash=pending.digest(ci), pending_hash=pending.digest(record),
                  cd_hash=pending.digest(success.read(cd_root / 'success.json', 'cd')),
                  services=entries, skipped=skipped, remaining=remaining(record, set(entries)))
    approval = 'manual-' + pending.digest(result)
    require(main_ref() == revision, 'GitOps main changed')
    if mode != 'manual-preview':
        require(entries and approval == mode, 'Empty or changed manual inventory')
        confirm(ci_root, cd_root, record, result, build)
    return dict(result, approval=approval, recorded=mode != 'manual-preview', cd_build=build)
