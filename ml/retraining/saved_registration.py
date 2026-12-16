"""Reuse verified completed recommendation evaluation for registration; never refit or rescore."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path

from ml.retraining import saved_evaluation as saved
from ml.retraining.evaluation_provenance import commit_value, saved_input_scope
from ml.retraining.recommendation_stages import digest_json, verified_candidate
from ml.retraining.recommendation_worker import RecommendationWorker, comparison_policy, factory, registration_evidence
from ml.retraining.steps import population_digest, recommendation_decision, recommendation_window

FORMAT = 'saved-recommendation-registration-v1'
METHODS = {'compare', 'register_candidate', 'live_feature_version', 'serving_validation_passed',
           'published_recommendation_passed'}


def completed_evaluation(spec, root):
    """Verify immutable past code receipts separately from the current executable."""
    if spec.get('format') != FORMAT:
        raise ValueError('Expected a saved recommendation registration spec')
    plan = saved.load(spec['evaluation_spec'])
    if plan.get('format') != saved.FORMAT or plan.get('task') != 'rec_model.compare':
        raise ValueError('Expected the original recommendation evaluation spec')
    origin = saved.origin_files(plan)
    context = json.loads((origin / 'rec_model/request.json').read_bytes())
    candidate = json.loads((origin / 'rec_model/candidate-id.json').read_bytes())
    publication = json.loads((origin / 'rec_model/publication.json').read_bytes())
    destination = Path(plan['output_directory']).resolve()
    expected_base = (origin / 'rec_model/evaluation-resume').resolve()
    if destination == expected_base or not destination.is_relative_to(expected_base):
        raise ValueError('Completed evaluation is outside the original run')
    for name, key in [('evaluation-execution.json', 'evaluation_execution'), ('comparison.json', 'comparison')]:
        if saved.checked(spec[key]).resolve() != destination / name:
            raise ValueError('Completed evaluation references another attempt')
    execution = saved.load(spec['evaluation_execution'])
    report = saved.load(spec['comparison'])
    old_code = saved.load(plan['evaluation_code_receipt'])
    evaluated_commit = commit_value(old_code.get('git_commit'))
    if (old_code.get('format') != saved.CODE_FORMAT or not old_code.get('files_sha256')
            or old_code['files_sha256'] != plan['evaluation_sources']
            or execution.get('evaluation_sources') != old_code['files_sha256']
            or execution.get('evaluation_code_version') != evaluated_commit
            or execution.get('format') != saved.FORMAT or execution.get('outcome') != 'success'
            or execution.get('registration') is not False or execution.get('service_switch') is not False
            or execution.get('origin_files') != plan['origin_files']
            or execution.get('input_manifest') != plan['input_manifest']
            or execution.get('comparison_sha256') != spec['comparison']['sha256']
            or execution.get('report_sha256') != digest_json(report)):
        raise ValueError('Completed evaluation evidence or historical code receipt differs')
    from ml.rec_model.lineage import input_code_receipt
    from ml.trial_registry import recommendation_contract
    names, price_policy = recommendation_contract()
    binding = {key: context[key] for key in ('run_id', 'current_version', 'sample_version',
                                           'snapshot_id', 'delta_versions', 'cutoff_utc')}
    training_commit = commit_value(context.get('code_version'))
    identity, training, _ = verified_candidate(origin / 'rec_model/candidate', names,
        {**binding, 'code_version': training_commit, 'features': names, 'price_policy': price_policy,
         'layout': 'dev', 'input_route': 'team', 'reconstruction': 'prepare_team_training_request'})
    if (context.get('model') != 'rec_model' or context['run_id'] != plan['origin_run_id']
            or execution.get('origin_run_id') != context['run_id']
            or plan['training_code_version'] != training_commit
            or execution.get('training_code_version') != training_commit
            or identity != plan['training_candidate_id'] or identity != candidate['training_candidate_id']
            or report.get('training_candidate_id') != identity
            or candidate['deploy_version'] != plan['deploy_version']
            or publication['deploy_version'] != plan['deploy_version']
            or report.get('candidate_version') != plan['deploy_version']
            or report.get('current_version') != context['current_version'] or report.get('run_id') != context['run_id']
            or training['ranker_sha256'] != plan['model_sha256']
            or execution.get('model_sha256') != plan['model_sha256']
            or publication['feature_version'] != plan['input_code_version']
            or execution.get('input_code_version') != plan['input_code_version']
            or input_code_receipt()['input_code_version'] != plan['input_code_version']
            or plan.get('bootstrap') != {'repeats': 1000, 'seed': training['seed']}):
        raise ValueError('Saved candidate, input definition or original request differs')
    saved.checked(plan['input_manifest'])
    if context.get('ml_input_binding', {}).get('manifest', plan['input_manifest']) != plan['input_manifest']:
        raise ValueError('Original request refers to another frozen input')
    verification = json.loads((destination / 'evaluation/verification.json').read_bytes())
    required = {'old_rules.jsonl', 'new_rules.jsonl', 'old_bundle.jsonl', 'new_bundle.jsonl', 'report.json'}
    checks = verification.get('sha256', {})
    if set(checks) != required or verification.get('binding', {}).get('candidate') != identity:
        raise ValueError('Completed ranking verification differs from the saved candidate')
    for name, expected in checks.items():
        if saved.checksum(destination / 'evaluation' / name) != expected:
            raise ValueError('Completed ranking output checksum differs: ' + name)
    raw_report = {k: v for k, v in report.items() if k != 'training_candidate_id'}
    raw_report['candidate_version'] = identity
    if json.loads((destination / 'evaluation/report.json').read_bytes()) != raw_report:
        raise ValueError('Completed comparison differs from its verified ranking report')
    counts = plan['expected_counts']
    for arm, left, right, metrics in (
            ('relation', 'new_rules.jsonl', 'old_rules.jsonl', ('candidate_recall', 'recall', 'ndcg')),
            ('ranking', 'new_bundle.jsonl', 'new_rules.jsonl', ('recall', 'ndcg')),
            ('bundle', 'new_bundle.jsonl', 'old_bundle.jsonl', ('candidate_recall', 'recall', 'ndcg'))):
        for metric in metrics:
            value = report[arm][metric]
            if (value['candidate_sha256'] != checks[left] or value['baseline_sha256'] != checks[right]
                    or value['bootstrap'] != {'unit': 'user', **plan['bootstrap']}
                    or any(value[key] != counts[key] for key in ('requests', 'requests_with_truth'))):
                raise ValueError('Completed evaluation file binding, counts or bootstrap differs')
    for name in required - {'report.json'}:
        path = destination / 'evaluation' / name
        ids = sha256(); total = labeled = 0
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                if line.strip():
                    row = json.loads(line)
                    ids.update((row['request_id'] + '\n').encode())
                    total += 1
                    labeled += bool(row['eligible_purchase_ids'])
        if ({'requests': total, 'requests_with_truth': labeled, 'request_id_order_sha256': ids.hexdigest()} != counts
                or population_digest(path) != report['bundle']['population_sha256']):
            raise ValueError('Completed ranking request order or population differs')
    recommendation_window(context, report['evaluation_period_utc'])
    decision = recommendation_decision(report, context['targets'])
    if decision != 'candidate' or execution.get('decision') != decision:
        raise ValueError('Only a successful eligible saved evaluation may continue to registration')
    return plan, origin, context, candidate, execution, report


class SavedWorker(RecommendationWorker):
    def __init__(self, inputs, output_root, context, candidate, report, evidence):
        super().__init__(inputs, output_root)
        self.saved_context, self.saved_candidate = context, candidate
        self.saved_report, self.saved_evidence = report, evidence

    def _same(self, context, candidate):
        if context != self.saved_context or candidate != self.saved_candidate:
            raise ValueError('Registration callback differs from the verified original request or candidate')

    def compare(self, context, candidate):
        self._same(context, candidate)
        return self.saved_report

    def evaluation_evidence(self, context, candidate):
        self._same(context, candidate)
        return self.saved_evidence


@contextmanager
def verified_worker(spec, root, inputs, output_root):
    plan, origin, context, candidate, execution, report = completed_evaluation(spec, root)
    receipt = saved.load(spec['registration_code_receipt'])
    registration_commit = saved.verified_execution_code(
        {'evaluation_code_receipt': spec['registration_code_receipt'],
         'evaluation_sources': receipt.get('files_sha256')}, root)
    if Path(output_root).resolve() != origin.parent:
        raise ValueError('Registration output root differs from the original run')
    if (Path(inputs.path).resolve() != saved.checked(plan['input_manifest']).resolve()
            or inputs.checksum != plan['input_manifest']['sha256']):
        raise ValueError('Configured input adapter differs from the saved manifest')
    evidence = {'format': FORMAT, 'training_code_version': context['code_version'],
        'evaluation_code_version': execution['evaluation_code_version'], 'registration_code_version': registration_commit,
        **{key: spec[key] for key in ('evaluation_spec', 'evaluation_execution', 'comparison', 'registration_code_receipt')}}
    with saved_input_scope(context, registration_commit):
        selected = json.loads((origin / 'rec_model/selection.json').read_bytes())
        if inputs._selected_input(context) != selected:
            raise ValueError('Saved registration selection differs')
        inputs.verify_inputs(context)
        original = origin / 'rec_model'
        comparison_policy(json.loads((original / 'publication.json').read_bytes()))
        registration_evidence(original, context, candidate['training_candidate_id'],
            json.loads((original / 'candidate/training.json').read_bytes()),
            json.loads((original / 'relation.json').read_bytes()), persist=False)
        worker = SavedWorker(inputs, output_root, context, candidate['deploy_version'], report, evidence)
        try:
            yield worker, context, candidate['deploy_version']
        finally:
            saved.origin_files(plan)
            saved.verified_execution_code({'evaluation_code_receipt': spec['registration_code_receipt'],
                'evaluation_sources': receipt['files_sha256']}, root)
            completed_evaluation(spec, root)


def check(spec, root, inputs, output_root):
    """Validate the complete registration gate without packaging or external writes."""
    with verified_worker(spec, root, inputs, output_root) as (worker, context, candidate):
        return {'registration_preflight_passed': True, 'origin_run_id': context['run_id'],
                'candidate': candidate, **worker.evaluation_evidence(context, candidate),
                'evaluation_executed': False, 'registered': False, 'service_switched': False}


def configured_call(method, context, args, input_factory, output_root, path, checksum):
    if method not in METHODS:
        raise ValueError('Saved registration cannot prepare inputs, train or rebuild relations')
    import os
    if os.environ.get('ML_RECOMMENDATION_EVALUATION_RESUME_SPEC') or os.environ.get('ML_RECOMMENDATION_EVALUATION_RESUME_SHA256'):
        raise ValueError('Do not configure evaluation and registration resume together')
    spec = saved.load({'path': path, 'sha256': checksum})
    root = Path(__file__).resolve().parents[2]
    with verified_worker(spec, root, factory(input_factory), output_root) as (worker, original, candidate):
        if context != original or (method != 'live_feature_version' and tuple(args) != (candidate,)):
            raise ValueError('Registration task differs from the saved request or candidate')
        if method == 'live_feature_version' and args:
            raise ValueError('Unexpected arguments for the live feature callback')
        return getattr(worker, method)(context, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'bind-code', 'check'])
    parser.add_argument('--spec', type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--evaluation-spec', type=Path)
    parser.add_argument('--evaluation-spec-sha256')
    parser.add_argument('--evaluation-execution', type=Path)
    parser.add_argument('--evaluation-execution-sha256')
    parser.add_argument('--comparison', type=Path)
    parser.add_argument('--comparison-sha256')
    parser.add_argument('--code-receipt', type=Path)
    parser.add_argument('--code-receipt-sha256')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    ref = lambda path, sha: {'path': str(path.resolve()), 'sha256': sha}
    if args.action == 'prepare':
        spec = {'format': FORMAT, **{key: ref(getattr(args, key), getattr(args, key + '_sha256'))
                for key in ('evaluation_spec', 'evaluation_execution', 'comparison')}}
        completed_evaluation(spec, root)
        print(json.dumps(saved.write_new(args.output, spec)))
    elif args.action == 'bind-code':
        spec = saved.load(ref(args.spec, args.sha256))
        if 'registration_code_receipt' in spec:
            raise ValueError('Do not replace an existing registration code receipt')
        receipt = ref(args.code_receipt, args.code_receipt_sha256)
        saved.load(receipt)
        print(json.dumps(saved.write_new(args.output, {**spec, 'registration_code_receipt': receipt})))
    else:
        import os
        spec = saved.load(ref(args.spec, args.sha256))
        inputs = factory(os.environ['ML_RECOMMENDATION_INPUT_FACTORY'])
        print(json.dumps(check(spec, root, inputs, os.environ['ML_RETRAINING_OUTPUT_ROOT'])))


if __name__ == '__main__':
    main()
