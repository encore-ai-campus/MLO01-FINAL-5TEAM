"""Compare saved October purchase models and a frozen cart baseline without fitting."""

import argparse
import csv
import json
from pathlib import Path

from ml.conversion_model.data_prep.team_data import TeamSnapshot, load_samples
from ml.conversion_model.evaluation.coupon import first_coupon_indices
from ml.conversion_model.evaluation.session_metrics import evaluate
from ml.conversion_model.evaluation.session_order import ordered_predictions
from ml.conversion_model.models.cart import cart_rates, predict_cart
from ml.conversion_model.models.lightgbm.predict import load_booster
from ml.conversion_model.models.lightgbm.preprocessor import tabular_matrix
from ml.conversion_model.models.logistic.features import utc_datetime
from ml.conversion_model.models.logistic.model import (
    COUPON_MAX, COUPON_MIN, MODEL_FORMAT, LogisticModel, matrix, score_logistic,
)
from ml.conversion_model.storage import digest, read_json, rows_hash, staging_directory, write_json
from ml.conversion_model.workflows.train_october import PERIODS, SNAPSHOT_FILES, october_periods, training_rows


MODEL_FILES = ('logistic.json', 'lightgbm.txt', 'preprocessor.json')
EVALUATION_START = utc_datetime('2019-10-27T00:00:00Z')


def snapshot_for_evaluation(folder, receipt, sample):
    metadata = read_json(folder / 'snapshot.json')
    if (metadata['input_version'], metadata['label_version']) != (
        receipt['input_version'], receipt['label_version'],
    ):
        raise ValueError('Snapshot input or label version differs from training')
    if 'sample' in metadata and metadata['sample'] != sample.identity():
        raise ValueError('Snapshot and trained user sample do not match')
    return TeamSnapshot.load(folder)


def training_reference(folder, receipt, sample, windows):
    snapshot = snapshot_for_evaluation(folder, receipt, sample)
    sessions, predictions = set(), set()
    for key, period in zip(('train', 'validation'), PERIODS[:2], strict=True):
        rows, _, counts = training_rows(snapshot, sample, windows[period])
        expected = receipt[key]['shared_rows_sha256']
        if counts['shared_rows_sha256'] != expected:
            # Older reports predate the seq added solely for evaluation ordering.
            without_seq = ({field: value for field, value in row.items() if field != 'seq'} for row in rows)
            if rows_hash(without_seq) != expected:
                raise ValueError(f'{key} cohort differs from the saved training report')
        sessions.update(row['visit_id'] for row in rows)
        predictions.update(row['event_id'] for row in rows)
        if key == 'train':
            rates = cart_rates(rows)
        del rows
    return rates, sessions, predictions


def score_models(folder, rows):
    logistic_path = folder / 'logistic.json'
    if LogisticModel.load(logistic_path).model_format != MODEL_FORMAT:
        raise ValueError('Expected the October sequence logistic model')
    logistic_scores = score_logistic(read_json(logistic_path), matrix(rows)).tolist()
    preprocessor = read_json(folder / 'preprocessor.json')
    booster = load_booster(folder / 'lightgbm.txt')
    if booster.feature_name() != preprocessor['numeric_order'] + preprocessor['category_order']:
        raise ValueError('LightGBM and transformer feature orders differ')
    lightgbm_scores = booster.predict(tabular_matrix(rows, preprocessor), num_threads=2).tolist()
    return {'logistic': logistic_scores, 'lightgbm': lightgbm_scores}


def write_tables(folder, rows, probabilities, metrics):
    with (folder / 'comparison.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('model', 'session_weighted_ap', 'session_weighted_brier',
                         'first_coupon_sessions', 'first_coupon_purchase_sessions',
                         'first_coupon_actual_purchase_rate', 'first_coupon_mean_probability'))
        for name, model in metrics['models'].items():
            coupon = model['coupon']
            writer.writerow((name, model['session_weighted_ap'], model['session_weighted_brier'],
                             coupon['eligible_visits'], coupon['purchase_visits'],
                             coupon['actual_purchase_rate'], coupon['mean_probability']))
    order = ordered_predictions(rows, session_field='session_id', source_field='sequence')
    with (folder / 'first_coupon_targets.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('model', 'prediction_id', 'session_id', 'event_time_utc',
                         'source_sequence', 'seq', 'probability', 'label'))
        for name, scores in probabilities.items():
            for index in first_coupon_indices(rows, scores, order, session_field='session_id',
                                              lower=COUPON_MIN, upper=COUPON_MAX):
                row = rows[index]
                writer.writerow((name, row['prediction_id'], row['session_id'], row['event_time_utc'],
                                 row['sequence'], row.get('seq'), scores[index], row['label']))


def evaluate_october(sample_manifest, development, evaluation, models, output):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    report_path = models / 'report.json'
    report_hash = digest(report_path)
    receipt = read_json(report_path)
    config = receipt['config']
    windows = october_periods(config)
    start, end = windows[PERIODS[2]]
    if start != EVALUATION_START:
        raise ValueError('Expected the October 27–31 UTC development evaluation interval')
    sample = load_samples(sample_manifest).get(config['sample_bps'])
    if sample is None or sample.identity() != receipt['sample']:
        raise ValueError('User manifest differs from the saved training sample')
    files = {
        **{models / name: receipt['files_sha256'][name] for name in MODEL_FILES},
        **{development / name: receipt['snapshot_sha256'][name] for name in SNAPSHOT_FILES},
        report_path: report_hash,
    }
    if any(digest(path) != expected for path, expected in files.items()):
        raise ValueError('Saved model or development snapshot checksum mismatch')
    evaluation_hashes = {name: digest(evaluation / name) for name in SNAPSHOT_FILES}
    files.update({evaluation / name: value for name, value in evaluation_hashes.items()})

    rates, previous_sessions, previous_predictions = training_reference(development, receipt, sample, windows)
    snapshot = snapshot_for_evaluation(evaluation, receipt, sample)
    if snapshot.complete_before < end:
        raise ValueError('Snapshot does not cover the October development evaluation interval')
    rows, counts = snapshot.rows(sample, start, end)
    common = [row for row in rows if row['logistic_valid'] and row['lightgbm_valid']]
    if not common:
        raise ValueError('No confirmed development evaluation rows common to both models')
    if any(row['visit_id'] in previous_sessions or row['event_id'] in previous_predictions for row in common):
        raise ValueError('Evaluation shares a session or prediction with training or validation')
    evaluation_rows = [
        dict(row, prediction_id=row['event_id'], session_id=row['visit_id'], sequence=row['source_record'])
        for row in common
    ]
    probabilities = score_models(models, common)
    ids = [row['prediction_id'] for row in evaluation_rows]
    model_scores = {name: dict(zip(ids, values, strict=True)) for name, values in probabilities.items()}
    metrics = evaluate(evaluation_rows, model_scores, cart_rates_without_with=rates)
    probabilities['cart'] = predict_cart(rates, evaluation_rows)

    if any(digest(path) != expected for path, expected in files.items()):
        raise ValueError('Model or snapshot changed during evaluation')
    report = {
        'evaluation_period_utc': config[PERIODS[2]], 'sample': sample.identity(),
        'training_report_sha256': report_hash, 'training_config_sha256': receipt['config_sha256'],
        'model_files_sha256': receipt['files_sha256'],
        'development_snapshot_sha256': receipt['snapshot_sha256'],
        'evaluation_snapshot_sha256': evaluation_hashes,
        'evaluation_common_rows_sha256': rows_hash(evaluation_rows),
        'input_version': snapshot.input_version, 'label_version': snapshot.label_version,
        'cart_baseline': {'training_period_utc': config[PERIODS[0]], 'rates_without_with': rates},
        'coupon_interval': {'lower_inclusive': COUPON_MIN, 'upper_exclusive': COUPON_MAX},
        'counts': {**counts, 'confirmed_rows': len(rows), 'excluded_invalid_either_model': len(rows) - len(common)},
        'evaluation': metrics,
    }
    with staging_directory(output.parent) as staging:
        result = staging / 'result'
        result.mkdir()
        write_tables(result, evaluation_rows, probabilities, metrics)
        write_json(result / 'report.json', report)
        result.rename(output.absolute())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample', type=Path, required=True, help='Versioned user list manifest')
    parser.add_argument('--development', type=Path, required=True, help='Original training and validation snapshot')
    parser.add_argument('--evaluation', type=Path, required=True, help='October 27–31 observations, sessions and truth')
    parser.add_argument('--models', type=Path, required=True, help='Saved train_october output and report')
    parser.add_argument('--out', type=Path, required=True, help='New evaluation output directory')
    args = parser.parse_args()
    report = evaluate_october(args.sample, args.development, args.evaluation, args.models, args.out)
    print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
