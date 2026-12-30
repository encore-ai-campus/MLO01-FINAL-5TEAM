"""Persistent per-target receipts. CI and CD each own a separate local PVC."""
import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile

import dag_bundle

OUT = Path('.ci-results')
ROOT = Path('/var/lib/team5-success')
COMMIT = re.compile('[0-9a-f]{40}')
IMAGE = re.compile(r'seonghyeonjo2/final-project:([a-z0-9-]+)@(sha256:[0-9a-f]{64})')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def receipt(commit, image, role=None):
    match = IMAGE.fullmatch(image)
    require(COMMIT.fullmatch(commit) and match, 'Expected full commit and immutable image')
    if role is not None:
        tag = commit if role == 'ml-train' else commit[:7]
        require(match[1] == f'{role}-sha-{tag}', 'Wrong image role or commit')
    return dict(commit=commit, image=image, digest=match[2])


def add_matching_receipts(payload, ledger):
    """Join complete, same-revision receipts without expanding deployment scope."""
    for role, names in payload['images'].items():
        matching = [ledger['services'].get(name, {}) for name in names]
        if not matching or not all(row.get('commit') == payload['commit'] for row in matching):
            continue
        refs = {row['image'] for row in matching}
        if len(refs) != 1:
            raise ValueError('Conflicting CI publications for pending targets')
        ref, = refs
        receipt(payload['commit'], ref, role)
        if payload['published'].setdefault(role, ref) != ref:
            raise ValueError('Candidate receipt differs from CI ledger')


def published(candidate):
    entries = {}
    require(candidate['schema'] == 1, 'Unknown candidate')
    for role, item in candidate['images'].items():
        record = receipt(candidate['commit'], item['image'], role)
        require(item['targets'], 'Missing service')
        if role == 'data06' and 'gitops_revision' in candidate:
            record['scope'] = sorted(item['targets'])
        for target in item['targets']:
            require(re.fullmatch('[a-z0-9-]+', target) and target not in entries, 'Invalid service')
            entries[target] = record
    return entries


def observed(app, state):
    if 'template' in state:
        return state['template']
    name = {'spark': 'spark-decision', 'spark-nov-full': 'spark-decision', 'delta': 'delta-loader'}.get(app, app)
    containers = state[name]
    if app == 'redis-consumer':
        require(state['redis-recovery-watcher'] == {'watcher': containers['redis-consumer']},
                'Redis watcher and consumer differ')
    if app in ('frontend', 'redis-consumer'):
        policy_path = Path(__file__).resolve().parents[1] / 'argocd/container-policy.json'
        policy = json.loads(policy_path.read_bytes())[app]
        containers = {key: containers[key] for key, rule in policy.items() if rule['image'] == 'release'}
    images = set(containers.values())
    require(len(images) == 1, 'Mixed deployed images')
    return images.pop()


def effective_plan(plan, events):
    scope = admitted_plan(plan, events)
    rows = [row for row in events if row['event'] == 'service-recovery']
    if not rows:
        require(not any(row['event'] in ('restored', 'verification-failed') for row in events),
                'Unsuccessful rollout')
        return scope
    row, = rows
    restored, kept, final = row['restored'], row['kept'], row['gitops']
    apps = {a: i for a, i in scope['applications'].items() if i['action'] in ('sync', 'guarded')}
    evidence = events[:events.index(row)]
    failures = {e['app'] for e in evidence if e['event'] == 'verification-failed'}
    require(plan.get('gitops_revision') and COMMIT.fullmatch(final) and failures and failures <= set(restored)
            and restored and kept and restored == sorted(set(restored)) and set(restored) < apps.keys()
            and kept == sorted(apps.keys() - set(restored)) and events[-1]['event'] == 'release-complete'
            and events[-1]['gitops'] == final, 'Invalid partial recovery')
    require(sorted(e['app'] for e in events if e['event'] == 'restored') == restored
            and sorted(e['app'] for e in evidence if e['event'] == 'restored' and e['revision'] == final) == restored
            and sorted(e['app'] for e in evidence if e['event'] == 'verified' and e['gitops'] == final) == kept
            and sorted(e['app'] for e in evidence if e['event'] == 'started') == sorted(apps),
            'Incomplete partial recovery')
    return dict(plan, applications={name: apps[name] for name in kept})


def admitted_plan(plan, events):
    rows = [row for row in events if row['event'] == 'service-scope']
    if not rows:
        return plan
    row, = rows
    apps = plan['applications']
    eligible = {name for name, item in apps.items() if item['action'] in ('sync', 'guarded')}
    held, released = row['held'], row['released']
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(row['plan_hash'] == digest and plan.get('gitops_revision') and not plan.get('redeploy')
            and held and released and released == sorted(eligible - held.keys()) and held.keys() <= eligible
            and set(held.values()) <= {'WAIT', 'BLOCK'} and events[-1]['event'] == 'release-complete',
            'Invalid service scope')
    evidence = [e for e in events[:events.index(row)] if e['event'] == 'service-held']
    require(len(evidence) == len(held) and {e['app']: e['decision'] for e in evidence} == held
            and not any(e['event'] in ('started', 'verified', 'dag-projection') and e['app'] in held
                        for e in events), 'Invalid service exclusion')
    return dict(plan, applications={name: apps[name] for name in released})


def deployed_image(app, state, target):
    if target != 'airflow-worker-release':
        return observed(app, state)
    training = state['training']
    return training['worker'] if isinstance(training, dict) else training


def deployed(candidate, plan, events):
    plan = effective_plan(plan, events)
    commit = candidate['commit']
    require(plan['commit'] == commit, 'Plan mismatch')
    expected = published(candidate)
    selected = {app: item for app, item in plan['applications'].items()
                if item['action'] in ('sync', 'guarded')}
    if 'redeploy' in candidate:
        record = candidate['redeploy']
        expected = {record['target']: record}
        require(plan.get('redeploy') == record and len(selected) == 1 and not candidate['images']
                and next(iter(selected.values()))['images'] == {record['target']: record['image']},
                'Redeployment plan mismatch')
    if not selected:
        return {}
    require(events and events[0]['event'] == 'candidate' and events[0]['revision'] == commit,
            'Missing rollout start')
    entries = {}
    for row in events:
        require(row['event'] not in ('failed', 'error', 'manual-recovery', 'lock-retained'),
                'Unsuccessful rollout')
        if row['event'] != 'verified':
            continue
        app, state = row['app'], row['state']
        require(app in selected, 'Unexpected verification')
        item = selected.pop(app)
        if app == 'airflow' and item.get('dags') and not item['images']:
            continue  # DAG approval and hashes are audited separately from image receipts.
        if app == 'cloudflared':
            # Public images belong to the manifests and rollout audit, not the CI image ledger.
            require(not item['images'], 'Unexpected tunnel release image')
            continue
        # The scheduler and the training template share one Argo Application.
        for target, image in (item['images'] or {app: None}).items():
            actual = deployed_image(app, state, target)
            if image is not None:
                require(image == actual == expected[target]['image'], 'Unexpected deployed digest')
            # For a configuration-only sync, commit identifies the manifest, not the image source.
            entries[target] = receipt(commit, actual)
    require(not selected, 'Incomplete verification')
    return entries


def validate_dags(record):
    hashes = record['hashes']
    require(COMMIT.fullmatch(record['commit']) and isinstance(hashes, dict)
            and set(hashes) == set(dag_bundle.NAMES)
            and all(isinstance(v, str) and re.fullmatch('[a-f0-9]{64}', v) for v in hashes.values()),
            'Invalid Airflow DAG receipt')


def dag_receipt(candidate, plan=None, events=None):
    """Call after published/deployed. A held application has no CD receipt."""
    if 'dags' not in candidate:
        return None
    record = dict(commit=candidate['commit'], hashes=candidate['dags'])
    validate_dags(record)
    require(COMMIT.fullmatch(candidate.get('gitops_revision', ''))
            and candidate['manifests'] == ['airflow'] and 'airflow' in candidate['checks']
            and record['hashes'] == dag_bundle.hashes(Path(__file__).resolve().parents[2] / 'airflow/dags'),
            'Unverified Airflow DAG candidate')
    if plan is None:
        return record
    item = effective_plan(plan, events)['applications'].get('airflow', {})
    if item.get('action') not in ('sync', 'guarded'):
        return None
    rows = [row for row in events if row.get('app') == 'airflow'
            and row['event'] in ('dag-projection', 'verified')]
    require(plan['commit'] == record['commit'] and plan.get('gitops_revision') == candidate['gitops_revision']
            and item.get('dags') == record['hashes'] and events and events[-1]['event'] == 'release-complete'
            and [row['event'] for row in rows] == ['dag-projection', 'verified']
            and rows[0].get('hashes') == record['hashes'], 'Missing verified Airflow DAG projection')
    return record


def deferred_images(plan, head):
    """Record verified work only. No tag or digest is a publication receipt here."""
    require(head == plan['head'] and not plan['review_required'] and not plan['unmapped'],
            'Expected a normal plan for the current checkout')
    jobs = plan['ci']['builds']
    targets = plan['cd_candidates']['images']
    require(set(jobs) == set(plan['tags']) and set(jobs.values()) == set(targets),
            'Incomplete image plan')
    entries = {}
    for job, role in jobs.items():
        if job in plan.get('reused', {}):
            continue
        require(targets[role], 'Missing service')
        for name in targets[role]:
            require(name not in entries, 'Duplicate service')
            entries[name] = dict(role=role, commit=head)
    require(entries, 'No unpublished images')
    return entries


def validate_unpublished(entries, phase):
    require(phase == 'ci' and isinstance(entries, dict), 'Expected a CI publication queue')
    for name, item in entries.items():
        require(re.fullmatch('[a-z0-9-]+', name) and isinstance(item, dict)
                and set(item) == {'role', 'commit', 'build'}
                and isinstance(item['role'], str) and re.fullmatch('[a-z0-9-]+', item['role'])
                and isinstance(item['commit'], str) and COMMIT.fullmatch(item['commit'])
                and type(item['build']) is int and item['build'] > 0, 'Invalid unpublished image')


def read(path, phase):
    if not path.exists():
        return {'schema': 1, 'phase': phase, 'services': {}}
    data = json.loads(path.read_bytes())
    require(data['schema'] == 1 and data['phase'] == phase, 'Wrong state volume')
    if 'unpublished' in data:
        validate_unpublished(data['unpublished'], phase)
    for entry in data['services'].values():
        require(receipt(entry['commit'], entry['image'])['digest'] == entry['digest']
                and type(entry['build']) is int and entry['build'] > 0, 'Corrupt success record')
    if 'dags' in data:
        record = data['dags']
        validate_dags(record)
        require(type(record['build']) is int and record['build'] > 0
                and datetime.fromisoformat(record['time']).utcoffset() is not None, 'Corrupt DAG receipt')
    return data


def update(root, phase, build, changes, dags=None, *, deferred=None, initial_only=False):
    # Jenkins serializes each job. Lock the read/merge/replace as well on Linux agents.
    path = root / 'success.json'
    with (root / '.lock').open('a') as lock:
        if os.name == 'posix':
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        if initial_only:
            require(phase == 'cd' and changes and dags is None and deferred is None
                    and not os.path.lexists(path) and not os.path.lexists(root / 'pending-cd.json'),
                    'Refusing to overwrite CD state or pending work')
        data = read(path, phase)
        services = data['services']
        pending = data.get('unpublished', {})
        require(build > max((v['build'] for v in services.values()), default=0)
                and build > max((v['build'] for v in pending.values()), default=0)
                and build > data.get('dags', {}).get('build', 0), 'Stale build')
        if not changes and dags is None and not deferred:
            return data
        if deferred:
            require(not changes and dags is None, 'Cannot mix deferred work and success receipts')
            pending.update({name: dict(item, build=build) for name, item in deferred.items()})
            validate_unpublished(pending, phase)
            data['unpublished'] = pending
        now = datetime.now(timezone.utc).isoformat()
        if dags is not None:
            validate_dags(dags)
            data['dags'] = dict(dags, build=build, time=now)
        for name, record in changes.items():
            if name in pending:
                verified = receipt(record['commit'], record['image'], pending[name]['role'])
                require(verified['digest'] == record['digest'], 'Wrong publication digest')
                del pending[name]
            services[name] = dict(record, build=build, time=now)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            try:
                tmp.write(json.dumps(data, sort_keys=True, indent=2).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        return data


def already_accounted(entry, previous):
    if previous['digest'] == entry['digest']:
        return True
    # An inventory observes an existing deployment. Its timestamp cannot supersede
    # the exact newer CI publication identified when adopting the live image.
    baseline = previous.get('baseline', {})
    compared = baseline.get('compared_ci', {})
    if (baseline.get('source') == 'gitops-live' and compared.get('relation') == 'pending'
            and all(compared[key] == entry[key] for key in ('commit', 'digest', 'build'))):
        return False
    times = [datetime.fromisoformat(row['time']) for row in (entry, previous)]
    require(all(value.utcoffset() is not None for value in times), 'Expected timezone-aware receipts')
    # A more recent restoration or configuration sync must not be undone.
    return times[0] <= times[1]


def undeployed(ci_root, cd_root, head, excluded):
    # Build numbers belong to separate jobs. Compare content first, then UTC receipt times.
    ci = read(ci_root / 'success.json', 'ci')
    cd = read(cd_root / 'success.json', 'cd')
    built, deployed = ci['services'], cd['services']
    manifests = []
    latest, last = ci.get('dags'), cd.get('dags')
    if latest and 'airflow' not in excluded and (not last or (
            latest['hashes'] != last['hashes']
            and datetime.fromisoformat(latest['time']) > datetime.fromisoformat(last['time']))):
        # Carry only the target. CI must hash the current dev checkout and obtain fresh approval.
        manifests.append('airflow')
    images, published_refs = {}, {}
    for name, entry in sorted(built.items()):
        require(re.fullmatch('[a-z0-9-]+', name), 'Invalid service')
        role = IMAGE.fullmatch(entry['image'])[1].rsplit('-sha-', 1)[0]
        receipt(entry['commit'], entry['image'], role)
        if name in excluded:
            continue
        previous = deployed.get(name)
        if previous and already_accounted(entry, previous):
            continue
        images.setdefault(role, []).append(name)
        if entry['commit'] == head:
            require(published_refs.setdefault(role, entry['image']) == entry['image'],
                    'Conflicting CI receipts for the same image')
    return dict(commit=head, images=images, manifests=manifests, published=published_refs)


def require_mount():
    mounts = Path('/proc/self/mountinfo').read_text().splitlines()
    require(any(line.split()[4] == str(ROOT) for line in mounts), 'Missing persistent success volume')


def remember_publication(root, candidate, build):
    """Optional pointer only. Readers must still prove every digest against success.json."""
    if not candidate.get('gitops_revision') or not candidate.get('images'):
        return
    if candidate.get('manifests') or candidate.get('dags'):
        return
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write(json.dumps(dict(candidate=candidate, build=build), sort_keys=True).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(path, root / 'last-publication.json')
        finally:
            path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['ci', 'cd', 'ci-preflight', 'ci-defer', 'preflight'])
    args = parser.parse_args()
    phase = 'ci' if args.phase in ('ci', 'ci-preflight', 'ci-defer') else 'cd'
    require_mount()
    build = int(os.environ['BUILD_NUMBER'])
    if args.phase in ('ci-preflight', 'preflight'):
        update(ROOT, phase, build, {})
        if phase == 'cd':
            with (OUT / 'deployment.jsonl').open('x', encoding='utf8'):
                pass
        return
    if args.phase == 'ci-defer':
        plan = json.loads((OUT / 'plan.json').read_bytes())
        deferred = deferred_images(plan, os.environ['CI_REVISION'])
        data = update(ROOT, phase, build, {}, deferred=deferred)
        (OUT / 'ci-unpublished.json').write_text(
            json.dumps(data['unpublished'], indent=2, sort_keys=True), encoding='utf8')
        return
    candidate = json.loads((OUT / 'candidate.json').read_bytes())
    if phase == 'ci':
        changes = published(candidate)
        dags = dag_receipt(candidate)
        remember_publication(ROOT, candidate, build)
    else:
        plan = json.loads((OUT / 'plan.json').read_bytes())
        events = [json.loads(line) for line in (OUT / 'deployment.jsonl').read_bytes().splitlines()]
        changes = deployed(candidate, plan, events)
        dags = dag_receipt(candidate, plan, events)
    data = update(ROOT, phase, build, changes, dags)
    (OUT / (phase + '-success.json')).write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf8')


if __name__ == '__main__':
    main()
