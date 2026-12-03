"""Check task 177 model/evaluation receipts before task 202 registration, without publishing."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from ml.rec_model.relation_provenance import read_generation_report, utc_time
from ml.official_sample import validate_official_training
from ml.trial_registry import (
    MODEL_KEYS, REGISTRY_NAMES, check_relation_cutoff, tags_for, training_cutoff,
    training_files, verify_relation,
)


PURCHASE_SPLITS = {
    'training.parquet': 'training_period_utc',
    'validation.parquet': 'validation_period_utc',
    'development_evaluation.parquet': 'development_evaluation_period_utc',
}


def read(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def input_tables(name, report):
    """Local file hashes stay file hashes; never invent Delta table versions."""
    name = MODEL_KEYS.get(name, name)
    require(name in REGISTRY_NAMES, 'Unsupported model name')
    if name == 'conversion_model':
        return {file: report['splits'][split]['input_sha256'] for file, split in PURCHASE_SPLITS.items()}
    source = report['training_input']
    rebuilt = source['team_reconstruction']
    return {
        'official_october.parquet': source['october']['sha256'],
        'handoff_candidates.parquet': source['candidate_table']['sha256'],
        'team_events.sqlite': rebuilt['event_db_sha256'],
        'interest_batches.json': rebuilt['interest_batches_sha256'],
        **{'training_relation_' + cutoff: value for cutoff, value in source['snapshots'].items()},
    }


def sample_identity(record):
    keys = ('version', 'basis_points', 'users', 'user_list_sha256')
    identity = {key: record[key] for key in keys}
    require(identity['basis_points'] == 200 and type(identity['users']) is int and identity['users'] > 0,
            'Expected the official 2% sample identity')
    require(isinstance(identity['version'], str) and identity['version'].strip()
            and isinstance(identity['user_list_sha256'], str)
            and re.fullmatch(r'[0-9a-f]{64}', identity['user_list_sha256']), 'Invalid sample version or user checksum')
    return identity


def source_receipt(report):
    source = report['training_code']
    files = source['files_sha256']
    require(isinstance(files, dict) and bool(files), 'Missing recorded training sources')
    require(all(isinstance(name, str) and name and isinstance(value, str)
                and re.fullmatch(r'[0-9a-f]{64}', value) for name, value in files.items()),
            'Invalid recorded training source checksum')
    expected = sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(source['source_sha256'] == expected, 'Recorded training source manifest changed')
    return source['git_commit']


def submitted_evaluation(name, report, receipt, evaluation, base, original):
    """Bind registration metrics to the original task 177 submitted result."""
    require(evaluation.get('scope') == '177_submitted_first_evaluation',
            'Expected task 177 submitted evaluation, not October development metrics')

    def load_source(key, expected):
        path = Path(base) / evaluation[key]
        require(digest(path) == expected, 'Submitted evaluation source checksum differs')
        original[path] = expected
        return read(path)

    raw = load_source('source_evaluation', evaluation['source_evaluation_sha256'])
    if name == 'conversion_model':
        require(raw.get('scope') == '177_local_official_2pct_first_offline_holdout'
                and raw['training_commit'] == evaluation['code_version']
                and raw['model_sha256'] == evaluation['model_sha256']
                and raw['config_sha256'] == report['config_sha256'],
                'Purchase submitted result identifies another training run')
        require(raw['input_check']['roster_sha256'] == report['sample']['official_user_list_sha256'],
                'Purchase evaluation uses another official user list')
        require(raw['train_validation_development_session_overlap'] == 0
                and raw['first_purchase_timestamp_excluded'] is True,
                'Purchase evaluation leaks training sessions or purchase-time actions')
        result = raw['evaluation']
        model = result['models']['logistic']
        metrics = {key: model[key] for key in ('session_weighted_ap', 'session_weighted_brier')}
        metrics.update(prediction_ap=raw['per_prediction']['logistic']['ap'],
                       prediction_brier=raw['per_prediction']['logistic']['brier'],
                       first_coupon_sessions=model['coupon']['eligible_visits'])
        counts = {key: result[key] for key in ('prediction_rows', 'sessions', 'purchase_sessions')}
        require(raw['input_check']['sampled_sessions_checked'] == counts['sessions'],
                'Purchase evaluation session counts differ')
        source_period = raw['period_utc']
        boundary = report['config']['development_evaluation_period_utc'][1]
    else:
        inputs = raw['inputs_sha256']
        require(raw['code_version'] == evaluation['code_version']
                and inputs['model'] == evaluation['model_sha256']
                and inputs['model_manifest'] == evaluation['training_report_sha256']
                and inputs['policy'] == report['checksums']['policy.json'],
                'Recommendation submitted result identifies another model or policy')
        fixed = load_source('fixed_manifest', inputs['fixed_manifest'])
        sample = report['training_input']['team_sample']
        require(fixed['sources']['sample'] == sample['version']
                and fixed['sources']['user_list_sha256'] == sample['user_list_sha256']
                and fixed['requests_sha256'] == inputs['requests']
                and fixed['counts'] == raw['counts']
                and fixed['relations'] == raw['relations'],
                'Recommendation fixed evaluation inputs differ')
        metrics, counts = raw['metrics']['lightgbm'], raw['counts']
        source_period = fixed['period_utc']
        boundary = report['validation_end_utc']
    period = list(map(utc_time, source_period))
    require(period == list(map(utc_time, evaluation['evaluation_period_utc']))
            and period[0] >= utc_time(boundary), 'Submitted evaluation period differs or overlaps model selection')
    require(metrics == evaluation['metrics'] and counts == evaluation['counts'],
            'Submitted metrics or counts differ from the original result')
    evidence = {'source_evaluation_sha256': evaluation['source_evaluation_sha256'],
                'period_utc': evaluation['evaluation_period_utc'], 'counts': counts}
    require(receipt.get('evaluation_evidence') == evidence,
            'Receipt does not identify the submitted evaluation evidence')
    return {**evidence, 'scope': evaluation['scope'], 'automatic_promotion_approved': False}


def recommendation_times(report, relation, receipt):
    """Keep fitted component times separate from the relation DB's last source action."""
    requests = report['requests']
    key = 'last_raw_session_event_for_rankable_groups_utc'
    fitted = utc_time(requests['rank_train'][key])
    validation = utc_time(requests['validation'][key])
    training_end = utc_time(training_cutoff(report))
    split_value = report['early_stopping_window'][0]
    split = utc_time(split_value + 'T00:00:00Z' if len(split_value) == 10 else split_value)
    end = utc_time(report['validation_end_utc'])
    require(fitted < split <= validation < end and max(fitted, validation) <= training_end < end,
            'Recommendation training/early-stopping action times are inconsistent')
    relation_end = utc_time(relation['train_cutoff_at'])
    bundle_end = max(training_end, relation_end)
    require(utc_time(training_cutoff(receipt)) == bundle_end, 'Receipt cutoff differs from fitted bundle inputs')
    # This compares last source-action timestamps, never the time when the DB check ran.
    check_relation_cutoff(relation, receipt)
    return {
        'ranker_training_last_action_utc': fitted.isoformat(),
        'early_stopping_last_action_utc': validation.isoformat(),
        'training_bundle_last_action_utc': training_end.isoformat(),
        'relation_db_last_action_utc': relation_end.isoformat(),
        'registration_train_cutoff_at': bundle_end.isoformat(),
        'relation_data_cutoff_at': relation['data_cutoff_at'],
    }


def preflight(model_name, folder, receipt_path, evaluation_path, *, relation_export=None, relation_check=None):
    name = MODEL_KEYS.get(model_name, model_name)
    require(name in REGISTRY_NAMES, 'Unsupported model name')
    folder = Path(folder)
    report_path = folder / ('report.json' if name == 'conversion_model' else 'price-model.json')
    paths = [report_path, Path(receipt_path), Path(evaluation_path)]
    report, receipt, evaluation = map(read, paths)
    original = {path: digest(path) for path in paths}
    model_files = ('logistic.json',) if name == 'conversion_model' else ('ranker.txt', 'policy.json', 'request-samples.json')
    original.update({folder / filename: digest(folder / filename) for filename in model_files})
    tags = tags_for(name, receipt)
    validate_official_training(name, folder, receipt, report_bytes=report_path.read_bytes())
    require(report.get('training_executed') is True, 'The model has not completed training')
    commit = source_receipt(report)
    require(commit == tags['code_version'] == evaluation.get('code_version'),
            'Training, evaluation and registration code versions differ')
    require(evaluation.get('training_report_sha256') == original[report_path],
            'Evaluation does not identify this exact training report')
    require(evaluation.get('model_sha256') == receipt['model_sha256'],
            'Evaluation and registration identify different models')
    require(evaluation.get('metrics') == receipt['metrics'], 'Registration metrics differ from the evaluation')
    sample = report['sample'] if name == 'conversion_model' else report['training_input']['team_sample']
    identity = sample_identity(sample)
    require(sample_identity(evaluation['sample']) == identity
            and receipt.get('sample_version') == identity['version']
            and tags['dataset_version'] == identity['version'], 'Evaluation or receipt uses another sample')
    expected_tables = input_tables(name, report)
    require(receipt['input_tables'] == expected_tables, 'Receipt input files differ from the training report')
    period = list(map(utc_time, evaluation['evaluation_period_utc']))
    require(len(period) == 2 and period[0] < period[1], 'Invalid evaluation period')
    submitted = submitted_evaluation(name, report, receipt, evaluation, Path(evaluation_path).parent, original)
    relation = generation = None
    if name == 'conversion_model':
        require(relation_export is None and relation_check is None, 'Purchase registration has no relation table')
        require(report.get('mode') == 'offline_training' and report.get('model') == 'logistic',
                'Expected the completed task 177 logistic training run')
        last = utc_time(report['splits']['training_period_utc']['max_event_time_utc'])
        require(last == utc_time(training_cutoff(report)) == utc_time(training_cutoff(receipt)),
                'Purchase last training action differs')
        times = {'training_last_action_utc': last.isoformat(), 'registration_train_cutoff_at': last.isoformat()}
    else:
        require(relation_export is not None and relation_check is not None,
                'Recommendation requires the matching relation export and DB verification')
        from ml.rec_model.lineage import load_team_ranker, validate_bundle_lineage
        validate_bundle_lineage(report, expected_sample=sample)
        require(report.get('bundle_scope') == 'team_candidate'
                and evaluation.get('input_code_version') == report['input_code_version'],
                'Recommendation evaluation does not use the new team input contract')
        boundary = utc_time(report['validation_end_utc'])
        require(period[0] >= boundary, 'Recommendation evaluation overlaps model selection')
        # The load probe is after model selection; it does not claim a historical API request.
        load_team_ranker(folder, boundary.timestamp() + 1, expected_sample=sample)
        relation_export, relation_check = Path(relation_export), Path(relation_check)
        original.update({path: digest(path) for path in (relation_export, relation_check)})
        exported, verification = read(relation_export), read(relation_check)
        generation = read_generation_report(relation_export.parent)
        relation = verify_relation(exported, verification, generation)
        evaluated_relation = read(Path(evaluation_path).parent / evaluation['source_evaluation'])['relations']
        require(relation['retriever_version'] == evaluated_relation['retriever_version']
                and exported['checksums']['neighbors.json'] == evaluated_relation['source_json_sha256'],
                'Registration relation differs from the evaluated relation')
        for filename in ('item_neighbors.csv', 'neighbors.json'):
            path = relation_export.parent / filename
            require(digest(path) == exported['checksums'][filename], 'Relation export file checksum differs')
            original[path] = digest(path)
        times = recommendation_times(report, relation, receipt)
    files, settings = training_files(name, folder, receipt, relation)
    require(all(digest(path) == expected for path, expected in original.items()), 'An input changed during preflight')
    if generation is not None:
        require(read_generation_report(relation_export.parent) == generation,
                'Relation generation evidence changed during preflight')
    return {
        'scope': 'october_registration_preflight', 'status': 'local_checks_passed',
        'mlflow_model': REGISTRY_NAMES[name], 'tags': tags, 'metrics': receipt['metrics'],
        'sample': identity, 'input_tables': expected_tables, 'input_storage_kind': 'local_file_sha256',
        'training_report_sha256': original[report_path], 'evaluation_report_sha256': digest(evaluation_path),
        'receipt_sha256': digest(receipt_path), 'model_sha256': receipt['model_sha256'],
        'bundle_files_sha256': {key: sha256(value).hexdigest() for key, value in files.items()},
        'settings': settings, 'input_times': times, 'relation': relation,
        'evaluation_evidence': submitted,
        'version_reserved': False, 'mlflow_registered': False, 'current_pointer_changed': False,
        'production_changed': False, 'historical_git_checkout_rechecked': False,
        'T-VER-01': 'team_registration_unverified', 'T-VER-02': 'current_version_transition_unverified',
        'team_api': 'unverified',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-name', choices=tuple(REGISTRY_NAMES.values()), required=True)
    for name in ('training-folder', 'receipt', 'evaluation', 'out'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--relation-export', type=Path)
    parser.add_argument('--relation-check', type=Path)
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink():
        raise FileExistsError(args.out)
    result = preflight(args.model_name, args.training_folder, args.receipt, args.evaluation,
                       relation_export=args.relation_export, relation_check=args.relation_check)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    print(json.dumps({'status': result['status'], 'output': str(args.out)}))


if __name__ == '__main__':
    main()
