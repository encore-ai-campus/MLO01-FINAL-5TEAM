"""Compare frozen rule and hybrid rankings for card 220 without running a model."""

import argparse
from datetime import datetime, timedelta
from hashlib import file_digest
from itertools import zip_longest
import json
import math
from pathlib import Path
import re

from .comparison import paired_interval, product_ids, score_ranked_row


RULES = 'cart_recent_purchase_popularity'
HYBRID = 'protected_interest_then_lightgbm'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def read(path):
    value = json.loads(path.read_bytes())
    require(isinstance(value, dict), 'Expected a JSON object manifest')
    return value


def utc(value):
    require(isinstance(value, str), 'Expected an explicit UTC timestamp')
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(result.utcoffset() == timedelta(0), 'Expected an explicit UTC timestamp')
    return result


def rows(path):
    with path.open(encoding='utf-8') as source:
        for line in source:
            row = json.loads(line)
            require(isinstance(row, dict), 'Expected a JSON object for every request')
            yield row


def string_ids(row, field, limit=None):
    values = product_ids(row, field, limit)
    require(all(isinstance(value, str) and value.strip() for value in values), 'Expected string product IDs')
    return values


def read_frozen(folder):
    manifest = read(folder / 'manifest.json')
    path = folder / 'requests.jsonl'
    require(digest(path) == manifest['requests_sha256'], 'Frozen request content changed')
    start, end = map(utc, manifest['period_utc'])
    cutoff = utc(manifest['relations']['data_cutoff_at'])
    require(start < end and cutoff <= start, 'Invalid evaluation or relation period')
    frozen = list(rows(path))
    seen, users, truth_users = set(), set(), set()
    with_truth = 0
    for row in frozen:
        key, user = row['request_id'], row['user']
        require(isinstance(key, str) and key.strip() and key not in seen, 'Invalid or duplicate frozen request')
        require(isinstance(user, str) and user.strip(), 'Invalid frozen user')
        request, confirmed = utc(row['request_time_utc']), utc(row['confirmed_at_utc'])
        require(start <= request < end and cutoff < request < confirmed < end,
                'Request or confirmed truth lies outside the frozen period')
        truth = string_ids(row, 'eligible_purchase_ids')
        seen.add(key)
        users.add(user)
        if truth:
            with_truth += 1
            truth_users.add(user)
    counts = {'requests': len(frozen), 'users': len(users), 'with_truth': with_truth,
              'without_truth': len(frozen) - with_truth, 'users_with_truth': len(truth_users)}
    require(frozen and counts == manifest['counts'], 'Frozen request counts changed')
    return manifest, frozen


def check_evidence(frozen, manifest, rules, hybrid, evidence_path, model_folder, *, events, relations, interest_batches):
    from ml.rec_model.lineage import validate_bundle_lineage

    evidence = read(evidence_path)
    report_path = model_folder / 'price-model.json'
    report = read(report_path)
    paths = {'frozen_manifest_sha256': frozen / 'manifest.json', 'rules_sha256': rules,
             'hybrid_sha256': hybrid, 'training_report_sha256': report_path,
             'model_sha256': model_folder / 'ranker.txt', 'policy_sha256': model_folder / 'policy.json',
             'training_requests_sha256': model_folder / 'request-samples.json',
             'event_db_sha256': events, 'event_manifest_sha256': events.with_suffix('.manifest.json'),
             'relation_sha256': relations, 'interest_batches_sha256': interest_batches}
    hashes = {key: digest(path) for key, path in paths.items()}
    require(all(evidence.get(key) == value for key, value in hashes.items()), 'Comparison evidence checksum mismatch')
    require(evidence.get('requests_sha256') == manifest['requests_sha256'], 'Evidence uses different frozen requests')
    require(evidence.get('relations') == manifest['relations'], 'Evidence uses a different relation snapshot')
    require(hashes['event_db_sha256'] == manifest['sources']['index_sha256'], 'Frozen event index differs')
    require(hashes['relation_sha256'] == manifest['relations']['source_json_sha256'], 'Frozen relation source differs')
    validate_bundle_lineage(report)
    require(report.get('bundle_scope') == 'team_candidate'
            and report.get('serving_loader_accepts_input_version') is True,
            'Supply the completed 177 team candidate training report')
    require(evidence.get('input_code_version') == report['input_code_version'], 'Ranking input version differs')
    code = report.get('code_version')
    require(isinstance(code, str) and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', code)
            and evidence.get('code_version') == code, 'Missing or different training code commit')
    require(report['checksums']['ranker.txt'] == hashes['model_sha256']
            and report['checksums']['policy.json'] == hashes['policy_sha256']
            and report['checksums']['request-samples.json'] == hashes['training_requests_sha256'], 'Training artifact checksum mismatch')
    require(read(model_folder / 'policy.json') == report['policy'], 'Training policy differs')
    sample = report['training_input']['team_sample']
    require(sample['version'] == manifest['sources']['sample']
            and sample['user_list_sha256'] == manifest['sources']['user_list_sha256'], 'Training sample differs')
    require(manifest.get('model_sha256') in (None, hashes['model_sha256']), 'Frozen model differs')
    require(utc(report['validation_end_utc']) <= utc(manifest['period_utc'][0]),
            'Training or model selection overlaps the evaluation period')
    return {**hashes, 'requests_sha256': manifest['requests_sha256'], 'relations': manifest['relations'],
            'input_code_version': report['input_code_version'], 'code_version': code,
            'validation_end_utc': report['validation_end_utc']}, paths


def check_pair(frozen_rows, manifest, rules, hybrid):
    baseline, candidate = [], []
    for expected, left, right in zip_longest(frozen_rows, rows(rules), rows(hybrid)):
        require(expected is not None and left is not None and right is not None, 'Ranking files differ in length')
        for row, mode in ((left, RULES), (right, HYBRID)):
            require(row['request_id'] == expected['request_id'] and row['user'] == expected['user']
                    and set(string_ids(row, 'eligible_purchase_ids')) == set(expected['eligible_purchase_ids']),
                    'Request, user or truth differs from the frozen row')
            require(all(row.get(key) == expected.get(key) for key in
                        ('request_time_utc','confirmed_at_utc','session_id')), 'Request timing or session differs')
            ids, ranked = string_ids(row, 'candidate_ids', 100), string_ids(row, 'ranked_ids', 10)
            require(set(ranked).issubset(ids) and len(ranked) == min(10, len(ids)), 'Incomplete or unexpected top ten')
            require(row['retriever_version'] == manifest['relations']['retriever_version'], 'Different relation version')
            require(row['ranking_mode'] == mode, 'Ranking modes do not match the comparison')
        require(left['candidate_ids'] == right['candidate_ids'], 'Candidates or input order changed')
        require(isinstance(left.get('input_sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', left['input_sha256'])
                and left['input_sha256'] == right.get('input_sha256'), 'Candidate features differ or have no fingerprint')
        baseline.append(score_ranked_row(left))
        candidate.append(score_ranked_row(right))
    return baseline, candidate


def decision(ndcg, recall, thresholds, *, purchase_requests, minimum_requests):
    floor, drop = thresholds['ndcg_ci_floor_exclusive'], thresholds['maximum_recall_drop']
    require(all(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1
                for value in (floor, drop)), 'Invalid T-RET-05 thresholds')
    require(type(purchase_requests) is int and purchase_requests >= 0
            and type(minimum_requests) is int and minimum_requests >= 1, 'Invalid minimum sample count')
    enough_samples = purchase_requests >= minimum_requests
    lower, delta = ndcg['ci95'][0], recall['mean_delta']
    known = lower is not None and delta is not None
    ndcg_pass = known and lower > floor
    recall_pass = known and (delta >= -drop or math.isclose(delta, -drop, rel_tol=0, abs_tol=1e-12))
    passed = enough_samples and ndcg_pass and recall_pass
    reason = ('insufficient_requests' if not enough_samples else 'insufficient_users' if not known
              else 'criteria_passed' if passed else 'criteria_not_met')
    return {'decision': 'recommend_hybrid' if passed else 'keep_rules', 'reason': reason,
            'criteria': [{'metric': 'purchase-labelled requests', 'value': purchase_requests,
                          'operator': '>=', 'threshold': minimum_requests, 'passed': enough_samples},
                         {'metric': 'NDCG@10 delta CI95 lower', 'value': lower, 'operator': '>', 'threshold': floor,
                          'passed': bool(ndcg_pass)},
                         {'metric': 'Recall@10 delta', 'value': delta, 'operator': '>=', 'threshold': -drop,
                          'passed': bool(recall_pass)}], 'deployment_changed': False}


def compare(frozen, rules, hybrid, evidence_path, model_folder, repeats, seed, *, events, relations, interest_batches):
    require(type(repeats) is int and repeats >= 2, 'At least two user bootstrap resamples are required')
    require(type(seed) is int and seed >= 0, 'Expected a nonnegative bootstrap seed')
    manifest, frozen_rows = read_frozen(frozen)
    targets_path = Path(__file__).resolve().parents[2] / 'retraining/targets.json'
    targets_sha256 = digest(targets_path)
    targets = read(targets_path)
    require(manifest['thresholds'] == targets['T-RET-05'], 'Frozen thresholds differ from current T-RET-05')
    evidence, paths = check_evidence(frozen, manifest, rules, hybrid, evidence_path, model_folder,
                                   events=events, relations=relations, interest_batches=interest_batches)
    proof_hash = digest(evidence_path)
    baseline, candidate = check_pair(frozen_rows, manifest, rules, hybrid)
    intervals, table = {}, []
    for metric, label in (('ndcg', 'NDCG@10'), ('recall', 'Recall@10')):
        interval = paired_interval(candidate, baseline, metric, repeats, seed)
        intervals[metric] = interval
        means = [sum(r[metric] for r in ranked if r['has_truth']) / manifest['counts']['with_truth']
                 if manifest['counts']['with_truth'] else None for ranked in (baseline, candidate)]
        table.append({'metric': label, 'rules': means[0], 'hybrid': means[1],
                      'hybrid_minus_rules': interval['mean_delta'], 'ci95': interval['ci95']})
    require(all(digest(path) == evidence[key] for key, path in paths.items())
            and digest(frozen / 'requests.jsonl') == evidence['requests_sha256']
            and digest(evidence_path) == proof_hash and digest(targets_path) == targets_sha256,
            'Input changed during comparison')
    return {'scope': 'offline_development_ranking_comparison', 'period_utc': manifest['period_utc'],
            'counts': manifest['counts'], 'ranking_modes': {'rules': RULES, 'hybrid': HYBRID},
            'bootstrap': {'unit': 'user', 'repeats': repeats, 'seed': seed}, 'metrics': table,
            'comparisons': intervals, 'T-RET-05': decision(intervals['ndcg'], intervals['recall'], manifest['thresholds'],
                purchase_requests=manifest['counts']['with_truth'], minimum_requests=targets['T-RET-02']['rec_purchase_requests']),
            'evidence': {**evidence, 'comparison_evidence_sha256': proof_hash, 'targets_sha256': targets_sha256},
            'team_api_validation': 'unverified', 'historical_model_and_relation_availability': 'unverified'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('frozen', 'rules', 'hybrid', 'evidence', 'model-folder', 'events', 'relations', 'interest-batches', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=1000)
    parser.add_argument('--seed', type=int, default=20261116)
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise FileExistsError(args.output)
        result = compare(args.frozen, args.rules, args.hybrid, args.evidence, args.model_folder, args.repeats, args.seed,
                         events=args.events, relations=args.relations, interest_batches=args.interest_batches)
        with args.output.open('x', encoding='utf-8', newline='\n') as destination:
            destination.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
