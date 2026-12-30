"""Build a review record from CD receipts. This cannot grant rollback permission."""
import json
import pending_cd
import rollout


def review(plan, root):
    source = plan['commit']
    base = plan['gitops_revision']
    success = pending_cd.success
    if not all(success.COMMIT.fullmatch(value) for value in (source, base)):
        raise ValueError('invalid recovery revisions')
    deployed = success.read(root / 'success.json', 'cd')['services']
    rows = {}
    for app, item in plan['applications'].items():
        if item['action'] not in ('sync', 'guarded'):
            continue
        prior = {target: {key: deployed[target][key] for key in ('commit', 'digest', 'build')}
                 for target in item['images'] if target in deployed}
        row = dict(previous=prior, missing=sorted(set(item['images']) - prior.keys()))
        if app not in rollout.SAFE:
            row['requested_pair'] = [source, base]
            try:
                rollout.require_recovery([app], source, base)
                row['approved_pair'] = True
            except RuntimeError:
                row['approved_pair'] = False
        row['unchanged_images'] = sorted(
            name for name, ref in item['images'].items()
            if name in prior and prior[name]['digest'] == ref.split('@')[-1])
        rows[app] = row
    blocked = sorted(a for a, row in rows.items() if row.get('approved_pair') is False)
    return dict(review_only=True, plan_hash=pending_cd.digest(plan), services=rows,
                recovery_review_required=blocked)


if __name__ == '__main__':
    state = pending_cd.success
    state.require_mount()
    result = review(pending_cd.read(state.OUT / 'plan.json'), state.ROOT)
    (state.OUT / 'recovery-review.json').write_text(json.dumps(result, sort_keys=True), encoding='utf8')
