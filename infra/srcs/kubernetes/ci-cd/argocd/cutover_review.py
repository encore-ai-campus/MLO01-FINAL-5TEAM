"""Offline review only. No credentials, deploy commands or approval output."""
from copy import deepcopy
import json
import re
import sys

import gitops_cutover as cutover
from pending_cd import success
import policy_checks
import release

ROLES = {'redis-consumer': 'data06', 'feedback-bronze-1216': 'spark-stream', 'cart-worker': 'web'}


def revision(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{40}', value):
        raise ValueError('Expected a full revision')
    return value


def verified_image(name, data):
    ledger = data['ledger']
    candidate = data['candidate']
    row = ledger['services'][name]
    role = ROLES[name]
    entry = candidate['images'][role]
    sha = revision(candidate['commit'])
    image = entry['image']
    expected = success.receipt(sha, image, role)
    if candidate['schema'] != 1 or ledger['schema'] != 1:
        raise ValueError('Unknown evidence format')
    if (ledger['phase'] != 'ci' or type(data['build']) is not int or data['build'] <= 0
            or row['build'] != data['build'] or row['commit'] != sha
            or not isinstance(entry['targets'], list) or name not in entry['targets']):
        raise ValueError('CI evidence does not cover this target')
    if any(row[k] != value for k, value in expected.items()):
        raise ValueError('Image receipt mismatch')
    return image


def image_review(name, data):
    image = verified_image(name, data)
    pair = [revision(data['dev']), revision(data['main'])]
    candidate = data['candidate']
    pending = []
    if [candidate['commit'], candidate['gitops_revision']] != pair:
        pending.append('refresh-ci-evidence')
    if name == 'cart-worker':
        if data.get('db_schema_verified') is not True:
            pending.append('wait-db-schema')
        pending.extend(['verify-drain-or-first-handover', 'verify-worker-rollback'])
        return dict(image=image, pending=pending)
    if data['pairs'].get(name) != pair:
        pending.append('review-recovery-pair')
    draft = {} if 'refresh-ci-evidence' in pending else {name: pair}
    return dict(image=image, pending=pending, review_only_delta=draft)


def airflow_review(live, target, schedule):
    current = cutover.resources(live['items'])
    training = current['ConfigMap', 'airflow-training']['data']
    changed = set(schedule) - set(policy_checks.REPLAY_FIELDS)
    if changed or any(k in training and training[k] != v for k, v in schedule.items()):
        raise ValueError('Cannot overwrite existing replay settings')
    if schedule and not policy_checks.runtime_valid({**training, **schedule}):
        raise ValueError('Check complete training configuration before proposing a schedule')
    missing = [k for k in policy_checks.REPLAY_FIELDS if not training.get(k)]
    external = [*cutover.TRIAL_FILES, 'airflow-dag', 'airflow-task-release', 'airflow-training']
    projected = deepcopy(target)
    for key in external:
        projected.append(deepcopy(current['ConfigMap', key]))
    projected[-1]['data'].update(schedule)
    after = cutover.compare('airflow', dict(kind='List', items=projected), target)
    return dict(pending=cutover.compare('airflow', live, target), missing=missing, after_projection=after,
                training_additions={k: schedule[k] for k in missing if k in schedule},
                preserve=sorted(external))


def review(data):
    name = data['app']
    revision(data['main'])
    if name in ROLES:
        return image_review(name, data)
    if name == 'airflow':
        return airflow_review(data['live'], data['rendered'], data.get('schedule', {}))
    if name != 'mlflow':
        raise ValueError('Unsupported review target')
    live, target = data['live'], data['rendered']
    differences = cutover.compare(name, live, target)
    runtime = cutover.runtime_images(name, live, target)
    snapshot = cutover.mlflow_handover.snapshot(live, target, data['main'], differences, runtime)
    return dict(snapshot=snapshot, pending=['verify-store-and-locks', 'manual-sync-review', 'verify-readback'])


if __name__ == '__main__':
    try:
        request = json.load(sys.stdin, object_pairs_hook=release.unique)
        print(json.dumps(dict(mode='review-only', result=review(request)), sort_keys=True))
    except (TypeError, KeyError, ValueError, AttributeError, RuntimeError):
        sys.exit('Review blocked: invalid or incomplete evidence')
