"""Match an immutable CI publication to a later checkout without retagging it."""
import os
from pathlib import Path
import subprocess

import success

ROOT = Path(__file__).resolve().parents[5]
CLEANUP = 'infra/srcs/kubernetes/ci-cd/dispatcher/cleanup/policy.yaml'


def matches(record, ledger):
    expected = success.published(record['candidate'])
    for target, receipt in expected.items():
        actual = ledger['services'].get(target, {})
        if target in ledger.get('unpublished', {}) or actual.get('build') != record['source_build']:
            return False
        if any(actual.get(key) != value for key, value in receipt.items()):
            return False
    return bool(expected)


def independent(candidate, paths):
    import detect_changes as detector
    rules = detector.load_rules()
    jobs = {k for k, spec in rules['pipelines'].items() if spec['image'] in candidate['images']}
    if len(jobs) != len(candidate['images']):
        return False
    # The API and trainer share a compatibility contract.
    if {'api', 'ml-train'} & candidate['images'].keys():
        jobs.update(k for k, v in rules['pipelines'].items() if v['image'] in ('api', 'ml-train'))
    relevant = [p for p in paths if p != CLEANUP and not p.startswith(('docs/', 'infra/docs/'))]
    if any(p.startswith(('infra/', '.')) or detector.ignored_path(p) for p in relevant):
        return False
    plan = detector.plan(relevant, rules)
    return not (plan['review_required'] or plan['ci']['validate_manifests']
                or jobs.intersection(plan['ci']['checks']) or 'dispatcher' in plan['ci']['checks'])


def unchanged(candidate, head):
    source = candidate['commit']
    args = dict(cwd=ROOT, timeout=30, stderr=subprocess.DEVNULL)
    subprocess.run(['git', 'merge-base', '--is-ancestor', source, head], check=True, **args)
    diff = subprocess.check_output(['git', 'diff', '--no-renames', '--name-only', '-z',
                                    source, head, '--'], **args)
    return independent(candidate, diff.decode().split(chr(0))[:-1])


def compatible(record, head, root):
    candidate = record['candidate']
    if candidate['commit'] == head:
        return True
    if not (candidate.get('gitops_revision') and os.getenv('CD_GITOPS_ENABLED') == 'true'
            and not candidate.get('manifests') and not candidate.get('dags')
            and not os.getenv('CD_BACKEND_ONLY_REVISION')):
        return False
    try:
        return matches(record, success.read(root / 'success.json', 'ci')) and unchanged(candidate, head)
    except (OSError, ImportError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def bound(record, head, root):
    return record.get('checkout', record['candidate']['commit']) == head and compatible(record, head, root)


def verify_checkout(candidate, head):
    import pending_cd as pending
    record = pending.read(success.ROOT / pending.PENDING)
    return (pending.validate(record) == candidate and record.get('state', 'waiting') == 'waiting'
            and bound(record, head, pending.CI_ROOT))
