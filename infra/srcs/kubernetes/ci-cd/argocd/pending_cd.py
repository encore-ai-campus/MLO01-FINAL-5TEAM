"""Keep pending release intent on the CD volume across agent and dev changes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'dispatcher'))
import success
import receipt_scope
import discord_approval
import deployment_policy

CI_ROOT = Path('/var/lib/team5-published')
PENDING = 'pending-cd.json'
TICKET = 'pending-ticket.json'
REBUILD = 'pending-rebuild.json'
REBUILD_INTERVAL = 15 * 60
TTL = 24 * 60 * 60
SETTINGS = ('CD_STREAM_ENABLED', 'CD_SPARK_PROFILE', 'CD_STREAM_RUN_ID', 'CD_RECOVERY_PAIRS',
            'CD_TUNNEL_WINDOW', 'CD_DISCORD_APPROVAL_ENABLED', 'CD_DISCORD_GUILD_ID',
            'CD_DISCORD_CHANNEL_ID', 'CD_DISCORD_APPROVER_IDS', 'CD_DISCORD_PRIMARY_APPROVER_ID')
APPROVAL_TTL = discord_approval.APPROVAL_TTL


def read(path):
    return json.loads(path.read_bytes())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def settings():
    values = {name: os.getenv(name) for name in SETTINGS}
    if 'CD_REPLAY_RUN_ID' in os.environ:
        values['CD_REPLAY_RUN_ID'] = os.environ['CD_REPLAY_RUN_ID']
    if os.getenv('CD_GITOPS_ENABLED') == 'true':
        values['CD_GITOPS_ENABLED'] = 'true'
        values['cutover_targets'] = sorted(allowed_targets())
        if pin := deployment_policy.backend_revision():
            values['backend_revision'] = pin
        if 'CD_LIVE_DECISION_RUN_ID' in os.environ:
            values['CD_LIVE_DECISION_RUN_ID'] = os.environ['CD_LIVE_DECISION_RUN_ID']
        if 'CD_REDIS_LEGACY_SHA256' in os.environ:
            values['CD_REDIS_LEGACY_SHA256'] = os.environ['CD_REDIS_LEGACY_SHA256']
        if 'CD_JOB_EVIDENCE' in os.environ:
            values['CD_JOB_EVIDENCE'] = os.environ['CD_JOB_EVIDENCE']
    return digest(values)


def revision():
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if not success.COMMIT.fullmatch(sha):
        raise ValueError('Invalid CD checkout SHA')
    return sha


def dev():
    result = subprocess.check_output(['git', 'ls-remote', '--exit-code', 'origin', 'refs/heads/dev'],
                                     text=True, timeout=30, env=dict(os.environ, GIT_TERMINAL_PROMPT='0')).split()
    if len(result) != 2 or result[1] != 'refs/heads/dev' or not success.COMMIT.fullmatch(result[0]):
        raise ValueError('Cannot confirm dev head')
    return result[0]


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(json.dumps(data, sort_keys=True, indent=2).encode())
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def validate(record):
    candidate = record['candidate']
    if (record['schema'] != 1 or not success.COMMIT.fullmatch(candidate['commit'])
            or type(candidate['schema']) is not int or candidate['schema'] != 1
            or not {'schema', 'commit', 'images', 'manifests'} <= candidate.keys()
            or set(candidate) - {'schema', 'commit', 'images', 'manifests', 'base', 'checks', 'gitops_revision', 'dags',
                                'gitops_missing_sources'}
            or ('gitops_revision' in candidate and (not isinstance(candidate['gitops_revision'], str)
                or not success.COMMIT.fullmatch(candidate['gitops_revision'])))):
        raise ValueError('Invalid automatic CD candidate')
    if (type(record['source_build']) is not int or record['source_build'] <= 0
            or type(record['created']) is not int or type(record['attempts']) is not int or record['attempts'] < 0):
        raise ValueError('Invalid pending record')
    if record['candidate_hash'] != digest(candidate) or json.loads(record['candidate_text']) != candidate:
        raise ValueError('Pending candidate changed')
    intents(candidate)
    if record.get('state', 'waiting') not in ('waiting', 'applying', 'review'):
        raise ValueError('Invalid pending state')
    return candidate


def expired(record, now):
    return not 0 <= now - record['created'] < TTL


def allowed_targets():
    return deployment_policy.gitops_targets(os.getenv('CD_STREAM_ENABLED') == 'true')


def scope(images, manifests):
    if os.getenv('CD_GITOPS_ENABLED') != 'true':
        return images, manifests
    allowed = allowed_targets()
    # Only Airflow DAG changes enter image CD. Settings have their own review job.
    return ({role: names & allowed for role, names in images.items() if names & allowed},
            manifests & allowed & {'airflow'})


def intents(candidate):
    held = deployment_policy.missing_sources(candidate)
    images = {role: {target for target in entry['targets'] if deployment_policy.APP.get(target, target) not in held}
              for role, entry in candidate['images'].items()}
    return scope(images, set(candidate['manifests']) - held)


def eligible(candidate):
    if ('gitops_revision' in candidate) != (os.getenv('CD_GITOPS_ENABLED') == 'true'):
        raise ValueError('CI and CD GitOps modes differ')
    pin = deployment_policy.backend_revision()
    return (not pin or pin == candidate['commit']) and any(intents(candidate))


def required(record):
    if 'required' not in record:
        return intents(record['candidate'])
    value = record['required']
    images = {role: set(targets) for role, targets in value['images'].items()}
    return scope(images, set(value['manifests']))


def request(images, manifests, head):
    return dict(images={role: sorted(names) for role, names in images.items()},
                manifests=sorted(manifests), published={}, commit=head)


def union(previous, incoming):
    images, manifests = required(previous)
    added, names = intents(incoming)
    for role, targets in added.items():
        images.setdefault(role, set()).update(targets)
    return dict(images={role: sorted(targets) for role, targets in images.items()},
                manifests=sorted(manifests | names))


def covers(candidate, record):
    actual, manifests = intents(candidate)
    images, names = required(record)
    return names <= manifests and all(targets <= actual.get(role, set()) for role, targets in images.items())


def missing_intents(candidate, record):
    images, manifests = required(record)
    present, names = intents(candidate)
    remaining = {role: sorted(targets - present.get(role, set()))
                 for role, targets in images.items() if targets - present.get(role, set())}
    return dict(images=remaining, manifests=sorted(manifests - names))


def can_use_partial(candidate, record):
    if 'gitops_revision' not in candidate or record.get('state', 'waiting') != 'waiting':
        return False
    missing = missing_intents(candidate, record)
    # Keep a pending DAG and its scheduler/training image in the same release.
    present, manifests = intents(candidate)
    airflow_images = {'airflow-control', 'airflow-task', 'ml-train'}
    return not (('airflow' in missing['manifests'] and airflow_images & present.keys())
                or ('airflow' in manifests and airflow_images & missing['images'].keys()))


def candidate_ready(candidate, record):
    return covers(candidate, record) or can_use_partial(candidate, record)


def make_record(candidate_text, source_build, now):
    candidate = json.loads(candidate_text)
    record = dict(schema=1, candidate=candidate, candidate_text=candidate_text,
                  candidate_hash=digest(candidate), plan_hash=None, settings=settings(),
                  source_build=source_build, created=now, attempts=0)
    validate(record)
    return record


def request_rebuild(path, out, record, head, now):
    images, manifests = required(record)
    if (not images and not manifests) or deployment_policy.backend_revision() not in (None, head):
        return 3
    payload = request(images, manifests, head)
    for seed in (record['candidate'], record.get('seed')):
        if seed is not None and seed['commit'] == head:
            for role, entry in seed['images'].items():
                if role not in payload['images']:
                    continue
                ref = payload['published'].setdefault(role, entry['image'])
                if ref != entry['image']:
                    raise ValueError('Conflicting verified digests for the same commit')
    add_published_receipts(payload)
    # CI refreshes receipts on dequeue. New evidence alone is not new work.
    key = digest(dict(payload, published={}))
    last = record.get('rebuild', {})
    send = last.get('key') != key or now - last['time'] >= REBUILD_INTERVAL
    if send:
        record['rebuild'] = dict(key=key, time=now)
    atomic_write(path, record)
    if send:
        atomic_write(out / REBUILD, payload)
    print('Pending targets retained. CI revalidation requested or already queued.')
    return 4


def add_published_receipts(payload):
    """Reuse a matching publication on the current commit, even across CI runs."""
    ledger = success.read(CI_ROOT / 'success.json', 'ci')
    success.add_matching_receipts(payload, ledger)


def published_scope(commit, entry, registered):
    """A subset is valid only when CI independently recorded that exact publication."""
    names = entry['targets']
    if (not isinstance(names, list) or not names or not set(names) <= set(registered)
            or len(set(names)) != len(names)):
        raise ValueError('Invalid data06 scope')
    services = success.read(CI_ROOT / 'success.json', 'ci')['services']
    expected = success.receipt(commit, entry['image'], 'data06')
    builds = set()
    for name in names:
        receipt = services.get(name, {})
        if receipt.get('scope') != sorted(names) or any(receipt.get(k) != v for k, v in expected.items()):
            raise ValueError('Unverified data06 publication scope')
        builds.add(receipt['build'])
    if len(builds) != 1:
        raise ValueError('Mixed data06 publications')
    return names


def recall(payload, now):
    """No synthesis, role substitution, partial bundles or mixed CI builds."""
    cached = CI_ROOT / 'last-publication.json'
    if not cached.is_file() or payload['manifests'] or os.getenv('CD_TRIGGER_ENABLED') != 'true':
        return None
    try:
        saved = read(cached)
        candidate = saved['candidate']
        record = make_record(json.dumps(candidate, sort_keys=True), saved['build'], now)
        images = {role: sorted(item['targets']) for role, item in candidate['images'].items()}
        if images != payload['images'] or not eligible(candidate) or candidate['manifests'] or candidate.get('dags'):
            return None
        ledger = success.read(CI_ROOT / 'success.json', 'ci')
        if receipt_scope.matches(record, ledger) and receipt_scope.compatible(record, payload['commit'], CI_ROOT):
            return dict(record, checkout=payload['commit'], state='waiting')
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return None


def collect_missing(root, out, now):
    if not all(os.getenv(flag) == 'true' for flag in ('CD_GITOPS_ENABLED', 'CD_APPLY_ENABLED',
               'CD_RECHECK_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED')):
        return 3
    if (root / PENDING).exists() or os.getenv('CD_SPARK_PROFILE') != 'spark-nov-full':
        return 3
    mounts = Path('/proc/self/mountinfo').read_text().splitlines()
    if not any(line.split()[4] == str(CI_ROOT) and 'ro' in line.split()[5].split(',') for line in mounts):
        raise ValueError('Missing read-only CI success volume')
    pin = deployment_policy.backend_revision()
    if pin and pin != revision():
        return 3
    allowed = allowed_targets()
    excluded = deployment_policy.RULES.keys() - allowed
    payload = success.undeployed(CI_ROOT, root, revision(), excluded)
    if any(name not in allowed for names in payload['images'].values() for name in names):
        raise ValueError('Unexpected service in published ledger')
    if not payload['images'] and not payload['manifests']:
        return 3
    if dev() != payload['commit']:
        raise ValueError('Wait for the current dev checkout before collecting images')
    record = recall(payload, now)
    if record:
        atomic_write(root / PENDING, record)
        (out / 'candidate.json').write_bytes(record['candidate_text'].encode())
        return 0
    return request_catchup(root, out, now, payload)


def request_catchup(root, out, now, payload):
    # This marker only rate-limits requests. The two success volumes remain authoritative.
    marker = root / 'catchup-request.json'
    last = read(marker) if marker.exists() else {}
    key = digest(payload)
    if last.get('key') == key and now - last['time'] < REBUILD_INTERVAL:
        return 3
    atomic_write(out / REBUILD, payload)
    atomic_write(marker, dict(key=key, time=now))
    print('Requesting CI revalidation for missing deployments:', payload['images'], payload['manifests'])
    return 4


def outside_backend_revision(candidate):
    pin = deployment_policy.backend_revision()
    return pin is not None and (not eligible(candidate) or revision() != pin)


def retry_stopped(path, record, now):
    retry = record.get('expiry_retry')
    if retry is None:
        return False
    if (not expired(record, now) and record['settings'] == settings()
            and (not retry.get('claimed') or record.get('approval'))):
        return False
    # An interrupted send cannot be distinguished from a delivered card.
    record.update(state='review', last_reason='approval-retry-stopped')
    record.pop('approval', None)
    atomic_write(path, record)
    return True


def take(root, out, now):
    path = root / PENDING
    if not path.exists():
        return collect_missing(root, out, now)
    record = read(path)
    candidate = validate(record)
    if record.get('state', 'waiting') != 'waiting':
        if record.get('rebuild_only') and record['settings'] != settings():
            return request_rebuild(path, out, record, dev(), now)
        print('Pending CD needs review before another attempt.')
        return 3
    if retry_stopped(path, record, now):
        print('Expired approval retry needs review.')
        return 3
    if not any(required(record)) or outside_backend_revision(candidate):
        print('Pending CD retained outside current release scope.')
        return 3
    head = dev()
    if (('expiry_retry' in record and record.get('checkout', candidate['commit']) != head)
            or ('gitops_revision' in candidate) != (os.getenv('CD_GITOPS_ENABLED') == 'true')
            or not receipt_scope.compatible(record, head, CI_ROOT) or not candidate_ready(candidate, record)
            or record.get('rebuild_only') is True):
        return request_rebuild(path, out, record, head, now)
    if revision() != head:
        raise ValueError('Scheduled checkout has not caught up with dev')
    if expired(record, now) or record['settings'] != settings() or record.get('checkout', candidate['commit']) != head:
        record = renew(record, now)
        record['checkout'] = head
        atomic_write(path, record)
    (out / 'candidate.json').write_bytes(record['candidate_text'].encode())
    return 0


def renew(record, now):
    # Keep the unprocessed target set, but request approval again.
    renewed = make_record(record['candidate_text'], record['source_build'], now)
    retained = ('attempts', 'required', 'waiting', 'rebuild', 'seed', 'seed_source_build')
    renewed.update({key: record[key] for key in retained if key in record})
    return renewed


def carry_waiting(record, previous, now):
    if 'waiting' in previous:
        record['waiting'] = previous['waiting']
    if (previous.get('state', 'waiting') == 'waiting' and not previous.get('rebuild_only')
            and not expired(previous, now)
            and all(record[key] == previous[key] for key in ('settings', 'candidate_hash', 'candidate_text'))):
        record.update(created=previous['created'], attempts=previous['attempts'],
                      plan_hash=previous['plan_hash'])
        if 'approval' in previous:
            record['approval'] = previous['approval']


def duplicate_decision(previous, incoming):
    validate(previous)
    same = previous['candidate_hash'] == incoming['candidate_hash']
    if previous['source_build'] == incoming['source_build'] and not same:
        raise ValueError('CI build supplied conflicting candidates')
    # A repeated CI handoff must not revive a rejected card or reset its budget.
    return same and ('expiry_retry' in previous or previous.get('last_reason') == 'approval-reject')


def register(root, out, now, source_build):
    path = root / PENDING
    record = make_record((out / 'candidate.json').read_bytes().decode(), source_build, now)
    candidate = record['candidate']
    if not eligible(candidate):
        print('CI receipts retained. No service eligible for automatic CD.')
        return 3
    if path.exists():
        previous = read(path)
        if duplicate_decision(previous, record):
            return 3
        combined = union(previous, candidate)
        previous['required'] = combined
        if previous.get('state') == 'applying':
            atomic_write(path, previous)
            print('Pending CD may have changed the cluster; reconcile it before another deployment.')
            return 3
        if previous['source_build'] > source_build:
            atomic_write(path, previous)
            if candidate_ready(previous['candidate'], previous):
                return 3
            return request_rebuild(path, out, previous, dev(), now)
        if source_build >= previous.get('seed_source_build', previous['source_build']):
            previous['seed'] = candidate
            previous['seed_source_build'] = source_build
        atomic_write(path, previous)
        head = dev()
        if not receipt_scope.compatible(record, head, CI_ROOT) or not candidate_ready(candidate, previous):
            return request_rebuild(path, out, previous, head, now)
        record['required'] = combined
        if 'rebuild' in previous:
            record['rebuild'] = previous['rebuild']
        carry_waiting(record, previous, now)
    else:
        atomic_write(path, record)
        head = dev()
    if not receipt_scope.compatible(record, head, CI_ROOT):
        return request_rebuild(path, out, record, head, now)
    if candidate['commit'] != head:
        record = renew(record, now)
        record['checkout'] = head
    atomic_write(path, record)
    return 0


def prepare(root, out, now):
    path = root / PENDING
    record = read(path)
    candidate = validate(record)
    plan = read(out / 'plan.json')
    if (record.get('state', 'waiting') != 'waiting' or not candidate_ready(candidate, record)
            or candidate['commit'] != plan['commit'] or not receipt_scope.bound(record, revision(), CI_ROOT)
            or record['candidate_text'].encode() != (out / 'candidate.json').read_bytes()
            or record['settings'] != settings() or expired(record, now)):
        raise ValueError('Candidate, plan, checkout or CD settings changed')
    head = dev()
    if record.get('checkout', candidate['commit']) != head:
        return request_rebuild(path, out, record, head, now)
    plan_hash = digest(plan)
    if record['plan_hash'] not in (None, plan_hash):
        raise ValueError('Saved deployment plan changed')
    if 'gitops_revision' in candidate and not any(
            item['action'] in ('sync', 'guarded') for item in plan['applications'].values()):
        record.update(state='review', last_reason='no-registered-target')
        record.pop('approval', None)
        atomic_write(path, record)
        return 3
    record['plan_hash'] = plan_hash
    atomic_write(path, record)
    atomic_write(out / TICKET, record)
    return 0


def verify(out, now, *, current=True):
    record = read(out / TICKET)
    validate(record)
    if ((current and (expired(record, now) or record.get('checkout', record['candidate']['commit']) != dev()))
            or record['settings'] != settings()
            or record['candidate_text'].encode() != (out / 'candidate.json').read_bytes()
            or record['plan_hash'] != digest(read(out / 'plan.json'))
            or not receipt_scope.bound(record, revision(), CI_ROOT)):
        raise ValueError('Candidate, plan, current dev or CD settings changed')
    return record


def active(root, out, now, *, current=True):
    ticket = verify(out, now, current=current)
    record = read(root / PENDING)
    validate(record)
    if any(record[key] != ticket[key] for key in
           ('candidate_text', 'plan_hash', 'settings', 'source_build', 'created')) or (
            record.get('checkout') != ticket.get('checkout')):
        raise ValueError('Pending CD ticket was replaced')
    return record


def waiting_ticket(root, out, now, plan):
    record = active(root, out, now)
    if record.get('state', 'waiting') != 'waiting' or record['plan_hash'] != digest(plan):
        raise ValueError('Pending CD attempt or rollout plan changed')
    return record


def hold_screening(plan, reason):
    # A timer must never re-approve a denied command or a blocked batch.
    success.require_mount()
    record = waiting_ticket(success.ROOT, success.OUT, int(time.time()), plan)
    record.update(state='review', last_reason=reason)
    record.pop('approval', None)
    atomic_write(success.ROOT / PENDING, record)


def recovery_blocked(root, out, now, plan):
    record = waiting_ticket(root, out, now, plan)
    record.update(state='review', last_reason='recovery-blocked')
    record.pop('approval', None)
    atomic_write(root / PENDING, record)


def begin(root, out, now, plan):
    record = waiting_ticket(root, out, now, plan)
    record['state'] = 'applying'
    atomic_write(root / PENDING, record)


def preflight_failed(root, out, now):
    # Only called by the lock owner after cleanup, never by a later timer.
    record = active(root, out, now, current=False)
    if record.get('state') != 'applying':
        raise ValueError('Pending attempt is no longer applying')
    record.update(state='review', last_reason='preflight-failed')
    record.pop('approval', None)
    atomic_write(root / PENDING, record)


def recovered(root, out, now):
    record = active(root, out, now, current=False)
    rows = audit_rows(out)
    while rows and rows[-1]['event'] == 'drain-released':
        rows.pop()
    if (record.get('state') != 'applying' or not rows
            or rows[0]['event'] != 'candidate' or rows[0]['revision'] != record['candidate']['commit']
            or rows[-1]['event'] != 'gitops-restored'):
        raise ValueError('No verified GitOps recovery')
    record.update(state='review', restored_revision=rows[-1]['gitops'])
    record.pop('approval', None)
    atomic_write(root / PENDING, record)


def finish(root, out, now):
    record = active(root, out, now, current=False)
    events = audit_rows(out)
    plan = read(out / 'plan.json')
    changes = success.deployed(record['candidate'], plan, events)
    dags = success.dag_receipt(record['candidate'], plan, events)
    ledger = read(out / 'cd-success.json')
    build = int(os.environ['BUILD_NUMBER'])
    if (ledger != success.read(root / 'success.json', 'cd')
            or (dags and any(ledger.get('dags', {}).get(k) != v for k, v in dict(dags, build=build).items()))
            or any(any(ledger['services'][name].get(key) != value
                       for key, value in dict(receipt, build=build).items())
                   for name, receipt in changes.items())):
        raise ValueError('Verified deployment ledger was not persisted')
    if record.get('state') == 'applying' and events and events[-1]['event'] == 'release-complete':
        effective = success.effective_plan(plan, events)
        if effective is not plan:
            remember_held(record, effective, events)
            atomic_write(root / PENDING, record)
            atomic_write(out / 'partial.json', record['required'])
        elif keep_remaining(record, plan):
            atomic_write(root / PENDING, record)
            atomic_write(out / 'partial.json', record['required'])
        else:
            (root / PENDING).unlink()
    elif events and events[-1]['event'] == 'nothing-to-deploy':
        retain_blocked(record, plan)
        record['state'] = 'review'
        record.pop('approval', None)
        atomic_write(root / PENDING, record)
        return 3
    else:
        raise ValueError('Missing deployment attempt')
    return 0


def keep_remaining(record, plan):
    if 'gitops_revision' not in record['candidate']:
        return retain_blocked(record, plan)
    missing = missing_intents(record['candidate'], record)
    if not any(missing.values()):
        return retain_blocked(record, plan)
    waiting = record.get('waiting', {'images': {}, 'manifests': []})
    # Keep both uncovered work and earlier policy holds across a partial release.
    record['waiting'] = combine_intents(waiting, missing)
    if not retain_blocked(record, plan):
        return False
    if record['required'] == missing:
        record['state'] = 'waiting'
    return True


def combine_intents(left, right):
    return dict(images={role: sorted(set(left['images'].get(role, [])) |
                                     set(right['images'].get(role, [])))
                        for role in left['images'].keys() | right['images'].keys()},
                manifests=sorted(set(left['manifests']) | set(right['manifests'])))


def remember_held(record, effective, events):
    images, manifests = required(record)
    waiting = record.get('waiting', {'images': {}, 'manifests': []})
    for role, names in waiting['images'].items():
        images.setdefault(role, set()).update(names)
    record['waiting'] = dict(images={k: sorted(v) for k, v in images.items()},
                             manifests=sorted(manifests | set(waiting['manifests'])))
    if not retain_blocked(record, effective):
        raise ValueError('Missing held candidate targets')
    record['waiting'] = record['required']
    held = next((row['held'] for row in events if row['event'] == 'service-scope'), {})
    record['last_reason'] = 'partial-release'
    if held and set(held.values()) == {'WAIT'} and not any(e['event'] == 'service-recovery' for e in events):
        record['state'] = 'waiting'


def retain_blocked(record, plan):
    # Preserve previously eligible WAIT targets if policy now holds them, even if other apps synced.
    waiting = record.get('waiting')
    if not waiting:
        return False
    applied = {name for name, item in plan['applications'].items()
               if item['action'] in ('sync', 'guarded')}
    deployed_targets = {target for name in applied for target in plan['applications'][name]['images']}
    if plan.get('suspended_operator'):
        deployed_targets.update(('spark', 'delta'))
    remaining = {role: sorted(set(targets) - deployed_targets)
                 for role, targets in waiting['images'].items() if set(targets) - deployed_targets}
    manifests = sorted(set(waiting['manifests']) - applied)
    if not remaining and not manifests:
        return False
    record.update(state='review', rebuild_only=True, required=dict(images=remaining, manifests=manifests))
    record.pop('approval', None)
    return True


def rejected(root, out, now):
    path = out / 'discord-approval.json'
    if not path.exists():
        return
    record = active(root, out, now, current=False)
    _, binding = discord_approval.load_request(out)
    decision = read(path)
    if (decision['decision'] in ('reject', 'expired') and decision['build'] == os.environ['BUILD_NUMBER']
            and all(decision[key] == value for key, value in binding.items())):
        if record.get('state', 'waiting') != 'waiting':
            raise ValueError('Approval no longer belongs to a waiting ticket')
        record.pop('approval', None)
        record.update(state='review', last_reason='approval-' + decision['decision'])
        if (decision['decision'] == 'expired' and 'expiry_retry' not in record
                and not expired(record, now) and os.getenv('CD_DISCORD_APPROVAL_ENABLED') == 'true'):
            record.update(state='waiting', expiry_retry={'binding': binding})
        atomic_write(root / PENDING, record)


def approval_step(root, out, now):
    if restore_approval(out, now):
        return 0
    ticket = read(out / TICKET)
    if 'expiry_retry' not in ticket:
        return 3
    # Recheck the original candidate and plan bytes. Consume the one extra card
    # before contacting Discord, even if the agent crashes during delivery.
    record = active(root, out, now)
    retry = record.get('expiry_retry')
    _, binding = discord_approval.load_request(out)
    if (record.get('state') != 'waiting' or not retry or retry.get('claimed')
            or retry != ticket['expiry_retry'] or retry['binding'] != binding
            or record.get('approval') or os.getenv('CD_DISCORD_APPROVAL_ENABLED') != 'true'):
        raise ValueError('Approval retry exhausted or candidate changed')
    retry['claimed'] = os.environ['BUILD_NUMBER']
    atomic_write(root / PENDING, record)
    print('Revalidated expired request. Requesting one new Discord decision.')
    return 3


def restore_approval(out, now):
    record = verify(out, now)
    approved = record.get('approval')
    if approved is None:
        return False
    _, binding = discord_approval.load_request(out)
    if (approved['decision'] != 'approve' or
            any(approved[key] != value for key, value in binding.items())):
        raise ValueError('Saved Discord decision does not match this release')
    timestamp = datetime.fromisoformat(approved['time'])
    if timestamp.tzinfo is None:
        raise ValueError('Approval time zone missing')
    age = now - timestamp.timestamp()
    if age >= APPROVAL_TTL:
        return False
    if timestamp > datetime.now(timezone.utc):
        raise ValueError('Approval time is in the future')
    # The original verified decision stays bound to the candidate and plan bytes.
    active = dict(approved, approved_build=approved.get('approved_build', approved['build']),
                  build=os.environ['BUILD_NUMBER'])
    atomic_write(out / 'discord-approval.json', active)
    discord_approval.verify(out)
    return True


def audit_rows(out):
    return [json.loads(line) for line in (out / 'deployment.jsonl').read_bytes().splitlines()]


def save(root, out, now):
    rows = audit_rows(out)
    if (not rows or rows[-1]['event'] != 'deferred'
            or any(row['event'] in ('started', 'staging-suspended', 'verified', 'verified-suspended', 'failed',
                                    'error', 'restored', 'manual-recovery', 'lock-retained') for row in rows)):
        raise ValueError('Only a deployment waiting before changes can be saved')
    record = active(root, out, now, current=False)
    if rows[0]['event'] != 'candidate' or rows[0]['revision'] != record['candidate']['commit']:
        raise ValueError('Wait audit belongs to a different candidate')
    if os.getenv('CD_DISCORD_APPROVAL_ENABLED') == 'true':
        discord_approval.verify(out)
        record['approval'] = read(out / 'discord-approval.json')
    plan = read(out / 'plan.json')
    eligible = {name: item for name, item in plan['applications'].items()
                if item['action'] in ('sync', 'guarded')}
    names = eligible.keys()
    targets = {target for item in eligible.values() for target in item['images']}
    if plan.get('suspended_operator'):
        targets.update(('spark', 'delta'))
    waiting = record.get('waiting', {'images': {}, 'manifests': []})
    images, manifests = intents(record['candidate'])
    for role, eligible_targets in images.items():
        if eligible_targets & targets:
            waiting['images'][role] = sorted(set(waiting['images'].get(role, ())) | (eligible_targets & targets))
    waiting['manifests'] = sorted(set(waiting['manifests']) | (manifests & names))
    record['waiting'] = waiting
    record['state'] = 'waiting'
    record['attempts'] += 1
    record['last_checked'] = now
    record['last_reason'] = rows[-1]['reason']
    if any(row['event'] == 'gitops-baseline-changed' for row in rows):
        record['rebuild_only'] = True
        record.pop('approval', None)
    atomic_write(root / PENDING, record)
    print('Pending CD candidate saved for the next scheduled check.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('eligible', 'take', 'register', 'prepare', 'verify', 'save',
                                          'approval', 'finish', 'rejected'))
    args = parser.parse_args()
    if args.action == 'eligible':
        return 0 if eligible(read(success.OUT / 'candidate.json')) else 3
    if os.getenv('CD_RECHECK_ENABLED') != 'true' or os.getenv('CD_APPLY_ENABLED') != 'true':
        raise ValueError('Scheduled CD recheck is disabled')
    success.require_mount()
    now = int(time.time())
    root, out = success.ROOT, success.OUT
    if args.action == 'register':
        return register(root, out, now, int(os.environ['CD_PENDING_SOURCE_BUILD']))
    if args.action == 'verify':
        active(root, out, now)
    elif args.action == 'approval':
        return approval_step(root, out, now)
    else:
        return dict(take=take, prepare=prepare, save=save, finish=finish, rejected=rejected)[args.action](root, out, now)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit('Pending CD failed: ' + (str(exc) if type(exc) is ValueError else type(exc).__name__))
