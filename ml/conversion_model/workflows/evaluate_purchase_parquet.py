"""Evaluate a saved logistic model and a training-period cart baseline on the October handoff."""

import argparse
import json
import re
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
from sklearn.metrics import average_precision_score, brier_score_loss

from ml.conversion_model.data_prep.purchase_parquet import read_splits, require, source_table
from ml.conversion_model.evaluation.session_metrics import evaluate
from ml.conversion_model.models.cart import cart_rates, predict_cart
from ml.conversion_model.models.logistic.model import LogisticModel, MODEL_FORMAT, score_logistic
from ml.conversion_model.storage import digest, read_json, staging_directory, write_json
from ml.conversion_model.evaluation.tables import write_tables
from ml.conversion_model.workflows.train_october import DEFAULT_CONFIG, PERIODS, october_periods


def cart_history(source, events):
    """Count carts through the current action, using the session assigned by the handoff."""
    require(events.event_id.is_unique and source.event_id.is_unique, 'Duplicate source event ID')
    ordered = source[['event_id', 'session_id', 'sequence', 'event_time_utc', 'user_id', 'product_id']].sort_values(
        ['session_id', 'event_time_utc', 'sequence'])
    require(not ordered.duplicated(['session_id', 'event_time_utc', 'sequence']).any(), 'Ambiguous session order')
    raw = events.set_index('event_id').reindex(ordered.event_id)
    ordered = ordered.set_index('event_id')
    require(raw.event_type.isin(['view', 'cart']).all()
            and raw.event_time.eq(ordered.event_time_utc).all()
            and raw.user_id.astype(str).eq(ordered.user_id).all()
            and raw.product_id.astype(str).eq(ordered.product_id).all()
            and raw.source_row.eq(ordered.sequence).all(), 'Handoff event differs from its original October row')
    return raw.event_type.eq('cart').groupby(ordered.session_id, sort=False).cumsum()


def validate_saved_model(receipt, identity, split_checks, reference, manifest_sha):
    sample = receipt['sample']
    require(all(sample.get(k) == identity[k] for k in ('version', 'basis_points', 'users', 'user_list_sha256')),
            'Saved model and evaluation user roster differ')
    require(receipt['input_version'] == identity['input_version'] and receipt['label_version'] == identity['label_version'],
            'Saved model uses a different input or label contract')
    if not reference:
        require(receipt.get('training_executed') is True and receipt.get('mode') == 'offline_training'
                and isinstance(receipt.get('training_code', {}).get('git_commit'), str)
                and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', receipt['training_code']['git_commit']),
                'Expected a completed 177 training run with its training commit')
        require(sample == identity and receipt.get('preparation_sha256') == manifest_sha
                and receipt.get('splits') == split_checks, '177 training and evaluation inputs differ')


def evaluate_handoff(sample, sample_identity, handoff, prepared, models, output, config, reference):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    model_path, receipt_path = models / 'logistic.json', models / 'report.json'
    prep_path = prepared / 'preparation.json'
    immutable = {p: digest(p) for p in (sample, sample_identity, handoff, config, model_path, receipt_path, prep_path)}
    receipt, preparation = read_json(receipt_path), read_json(prep_path)
    require(receipt['files_sha256']['logistic.json'] == immutable[model_path], 'Logistic file differs from its report')
    require(LogisticModel.load(model_path).model_format == MODEL_FORMAT, 'Unexpected model format')
    require(receipt['config_sha256'] == immutable[config] and receipt['config'] == read_json(config),
            'Evaluation config differs from the saved run')
    require(preparation['scope'] == 'offline_input_preparation_only', 'Unexpected preparation record')
    source, identity = source_table(handoff, sample, sample_identity, preparation)
    splits, checked = read_splits(source, prepared, preparation, october_periods(receipt['config']))
    validate_saved_model(receipt, identity, checked, reference, immutable[prep_path])
    october = identity['october_source']
    path = sample.parent / october['file']
    immutable[path] = october['sha256']
    columns = pq.read_schema(path).names
    ordinal = 'source_row' if 'source_row' in columns else 'event_seq'
    events = pd.read_parquet(path, columns=['event_id', 'event_type', 'event_time', 'user_id', 'product_id', ordinal])
    history = cart_history(source, events.rename(columns={ordinal: 'source_row'}))

    def rows_for(period, columns):
        record = preparation['purchase']['splits'][period]
        path = prepared / record['output']
        immutable[path] = record['sha256']
        rows = pd.read_parquet(path, columns=columns).rename(columns={'event_id': 'prediction_id'})
        # read_splits has already checked the binary labels against the handoff.
        rows['label'] = rows.label.astype('int8')
        rows['cart_count'] = history.loc[rows.prediction_id].to_numpy()
        return rows

    training = rows_for(PERIODS[0], ['event_id', 'label', 'session_id'])
    rates = cart_rates(training[['cart_count', 'label']].to_dict('records'))
    development = rows_for(PERIODS[2], ['event_id', 'session_id', 'event_time_utc', 'sequence', 'label'])
    development['event_time_utc'] = development.event_time_utc.map(pd.Timestamp.isoformat)
    rows = development.to_dict('records')
    features, labels = splits[PERIODS[2]]
    scores = score_logistic(read_json(model_path), features).tolist()
    comparison = evaluate(rows, {'logistic': dict(zip(development.prediction_id, scores, strict=True))},
                          cart_rates_without_with=rates)
    probabilities = {'logistic': scores, 'cart': predict_cart(rates, rows)}
    per_prediction = {name: {'ap': float(average_precision_score(labels, values)),
                             'brier': float(brier_score_loss(labels, values))}
                      for name, values in probabilities.items()}
    logistic = comparison['models']['logistic']
    report = {
        'scope': 'saved_reference_on_168' if reference else '177_model_on_168_development',
        'evaluation_period_utc': receipt['config'][PERIODS[2]], 'model_sha256': immutable[model_path],
        'training_report_sha256': immutable[receipt_path], 'preparation_sha256': immutable[prep_path],
        'training_performed_by_evaluator': False, 'sample': identity, 'evaluation_row_id_field': 'event_id',
        'cart_rates_without_with': rates, 'splits': checked, 'evaluation': comparison,
        'per_prediction': per_prediction,
        'code_version': (receipt.get('training_code') or {}).get('git_commit'),
        'metrics': {'session_weighted_ap': logistic['session_weighted_ap'],
                    'session_weighted_brier': logistic['session_weighted_brier'],
                    'prediction_ap': per_prediction['logistic']['ap'],
                    'prediction_brier': per_prediction['logistic']['brier'],
                    'first_coupon_sessions': logistic['coupon']['eligible_visits']},
    }
    require(all(digest(p) == expected for p, expected in immutable.items()), 'Input changed during evaluation')
    output.parent.mkdir(parents=True, exist_ok=True)
    with staging_directory(output.parent) as stage:
        result = stage / 'evaluation'
        result.mkdir()
        write_tables(result, rows, probabilities, comparison, id_column='event_id')
        write_json(result / 'report.json', report)
        result.rename(output.resolve())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('sample', 'sample-identity', 'handoff', 'prepared', 'models', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--reference', action='store_true', help='Evaluate an earlier model as a reference only')
    args = parser.parse_args()
    result = evaluate_handoff(args.sample, args.sample_identity, args.handoff, args.prepared, args.models,
                              args.out, args.config, args.reference)
    print(json.dumps({'scope': result['scope'], 'output': str(args.out), 'models': result['evaluation']['models']},
                     allow_nan=False))


if __name__ == '__main__':
    main()
