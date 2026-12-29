"""Review one first worker replacement offline. No patch, sync or approval is produced."""
import argparse
import json
from pathlib import Path
import sys

import yaml

import success

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'argocd'))
import gitops_cutover as cutover
import release

JOBS = {'cart-worker': 'frontend', 'conversion-request-worker': 'conversion-worker'}


def candidate_image(args):
    candidate = json.loads(args.candidate.read_bytes(), object_pairs_hook=release.unique)
    job = JOBS[args.app]
    success.require(type(candidate['schema']) is int and candidate['schema'] == 1
                    and success.COMMIT.fullmatch(args.head) and candidate['commit'] == args.head
                    and success.COMMIT.fullmatch(args.revision) and candidate['gitops_revision'] == args.revision
                    and isinstance(candidate['checks'], list) and job in candidate['checks']
                    and 'redeploy' not in candidate, 'Check source, GitOps baseline and worker CI')
    pipelines = release.load_rules()['pipelines']
    roles = {p['image']: p for p in pipelines.values()}
    # Validate the intact candidate, including the frontend target of a shared web image.
    release.select_images(candidate, roles, {}, feedback=True)
    record = success.published(candidate).get(args.app)
    success.require(record and record['image'] == candidate['images'][pipelines[job]['image']]['image'],
                    'Expected a published worker image')
    ledger = success.read(args.success, 'ci')
    saved = ledger['services'].get(args.app)
    success.require(saved and saved['build'] == args.build
                    and not ledger.get('unpublished', {}).get(args.app)
                    and all(saved[key] == value for key, value in record.items()),
                    'Missing or inconsistent worker publication receipt')
    return record['image']


def baseline(app, live, rendered):
    evidence = cutover.runtime_images(app, live, rendered)
    success.require(evidence['active'] == 1 and not evidence['terminating'] and evidence['runtime_match'],
                    'Unstable worker or unavailable rollback digest')
    key = ('Deployment', app)
    old = cutover.resources(live['items'])[key]['spec']['template']['spec']
    new = cutover.resources(rendered)[key]['spec']['template']['spec']
    before, = old['containers']
    previous = cutover.worker_image(app, rendered, legacy=True)
    changes = set(cutover.compare(app, live, rendered))
    # Report the known first-adoption differences only. The activation gate stays strict.
    if app == 'cart-worker' and before['image'] == previous.split('@')[0]:
        changes.discard('cart-worker.cart-worker.image')
    if old.get('terminationGracePeriodSeconds', 30) == 30 and new.get('terminationGracePeriodSeconds') == 90:
        changes.discard(app + '.terminationGracePeriodSeconds')
    success.require(not changes, 'Review worker baseline differences: ' + ', '.join(sorted(changes)))
    return previous


def review(args, live, rendered):
    previous = baseline(args.app, live, rendered)
    image = candidate_image(args)
    success.require(image.split('@')[1] != previous.split('@')[1], 'Worker digest already running')
    return dict(mode='review-only', app=args.app, build=args.build, commit=args.head,
                gitops_revision=args.revision, previous=previous, candidate=image)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', choices=sorted(JOBS), required=True)
    parser.add_argument('--build', type=int, required=True)
    parser.add_argument('--head', required=True, help='Reviewed dev SHA')
    parser.add_argument('--revision', required=True, help='Reviewed GitOps main SHA')
    for name in ('candidate', 'success', 'live', 'rendered'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    live = json.loads(args.live.read_bytes(), object_pairs_hook=release.unique)
    rendered = list(yaml.safe_load_all(args.rendered.read_bytes()))
    print(json.dumps(review(args, live, rendered), sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, yaml.YAMLError):
        sys.exit('Worker review blocked. Verify the inventory, Git revisions and Jenkins receipts.')
