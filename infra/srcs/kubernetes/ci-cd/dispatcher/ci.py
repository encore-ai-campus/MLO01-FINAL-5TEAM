"""Prepare one pinned checkout and collect image receipts. No deployment access."""
import argparse
import json
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[5]
OUT = Path('.ci-results')
REPO = 'seonghyeonjo2/final-project'
PIPELINES = {'frontend', 'backend', 'ml', 'redis-consumer', 'spark',
             'spark-decision', 'day-close', 'airflow', 'mlflow'}


def prepare(repo, base, head, full=False):
    from detect_changes import detect, load_rules
    if not re.fullmatch('[a-f0-9]{40}', head) or (base and not re.fullmatch('[a-f0-9]{40}', base)):
        raise ValueError('Use the full checkout and previous successful commit IDs')
    current = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    if head != current:
        raise ValueError('The checkout changed before planning')
    rules = load_rules()
    if set(rules['pipelines']) != PIPELINES:
        raise ValueError('Update CI tests and image checks for the new pipeline list')
    plan = detect(repo, base or None, head, rules)
    if full and not plan['review_required']:
        jobs = rules['pipelines']
        plan['ci']['checks'] = sorted(set(plan['ci']['checks']) | PIPELINES)
        plan['ci']['builds'] = {k: v['image'] for k, v in jobs.items()}
        plan['cd_candidates']['images'] = {v['image']: v['targets'] for v in jobs.values()}
    plan['full'] = full
    plan['tags'] = {}
    for job, role in sorted(plan['ci']['builds'].items()):
        if not re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', role):
            raise ValueError('Invalid image role')
        sha = head if job == 'ml' else head[:7]
        plan['tags'][job] = f'{REPO}:{role}-sha-{sha}'
    return plan


def candidate(plan, receipts, publish):
    """Only a fully checked, published set can be consumed by a separate CD job."""
    if not publish or plan['review_required']:
        raise ValueError('An unpublished or review-only plan has no release')
    if set(receipts) != set(plan['tags']):
        raise ValueError('Missing or unexpected publication receipt')
    images = {}
    for job, tag in plan['tags'].items():
        digest = receipts[job]
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            raise ValueError(f'Invalid digest for {job}')
        role = plan['ci']['builds'][job]
        images[role] = {'image': f'{tag}@{digest}', 'targets': plan['cd_candidates']['images'][role]}
    return {'schema': 1, 'commit': plan['head'], 'base': plan['base'], 'images': images,
            'manifests': plan['cd_candidates']['manifests'], 'checks': plan['ci']['checks']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'collect'])
    parser.add_argument('--head', required=True)
    parser.add_argument('--base')
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    if args.action == 'plan':
        plan = prepare(ROOT, args.base, args.head, args.full)
        OUT.mkdir(exist_ok=False)
        (OUT / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n', encoding='utf8')
        # Only validated service names and tags cross into the Jenkins pipeline.
        (OUT / 'checks').write_text(' '.join(plan['ci']['checks']), encoding='ascii')
        (OUT / 'builds').write_text(' '.join(plan['tags']), encoding='ascii')
        (OUT / 'mode').write_text('unmapped' if plan['unmapped'] else
                                  'bootstrap' if plan['review_required'] else 'normal', encoding='ascii')
        for job, tag in plan['tags'].items():
            (OUT / (job + '.tag')).write_text(tag, encoding='ascii')
        print(json.dumps({key: plan[key] for key in ('base', 'head', 'ci', 'review_required', 'unmapped')}))
    else:
        plan = json.loads((OUT / 'plan.json').read_text(encoding='utf8'))
        if args.head != plan['head']:
            raise ValueError('Commit differs from plan')
        receipts = {p.stem: p.read_text(encoding='ascii').strip() for p in OUT.glob('*.digest')}
        result = candidate(plan, receipts, args.publish)
        if result['images'] or result['manifests']:
            (OUT / 'candidate.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf8')


if __name__ == '__main__':
    main()
