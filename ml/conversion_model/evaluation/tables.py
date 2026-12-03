"""Write the same session metrics and first coupon rows used by the evaluator."""

import csv

from ml.conversion_model.evaluation.coupon import first_coupon_indices
from ml.conversion_model.evaluation.session_order import ordered_predictions
from ml.conversion_model.models.logistic.model import COUPON_MAX, COUPON_MIN


def write_tables(folder, rows, probabilities, metrics, *, id_column='prediction_id'):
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
        writer.writerow(('model', id_column, 'session_id', 'occurred_at', 'source_sequence', 'seq',
                         'probability', 'label'))
        for name, scores in probabilities.items():
            for index in first_coupon_indices(rows, scores, order, session_field='session_id',
                                              lower=COUPON_MIN, upper=COUPON_MAX):
                row = rows[index]
                writer.writerow((name, row['prediction_id'], row['session_id'], row['event_time_utc'],
                                 row['sequence'], row.get('seq'), scores[index], row['label']))
