import unittest
import csv
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from ml.conversion_model.workflows.evaluate_purchase_parquet import cart_history, validate_saved_model
from ml.conversion_model.evaluation.session_metrics import evaluate
from ml.conversion_model.evaluation.tables import write_tables


class CartHistoryTest(unittest.TestCase):
    def setUp(self):
        timestamp = pd.Timestamp('2019-10-27', tz='UTC')
        self.source = pd.DataFrame({
            'event_id': ['second', 'third', 'separate', 'first'], 'session_id': ['s', 's', 't', 's'],
            'sequence': [2, 3, 4, 1], 'event_time_utc': [timestamp] * 4,
            'user_id': ['7'] * 4, 'product_id': ['8'] * 4,
        })
        self.events = self.source.rename(columns={'event_time_utc': 'event_time', 'sequence': 'source_row'}).copy()
        self.events['event_type'] = ['cart', 'view', 'view', 'view']

    def test_same_timestamp_and_independent_session(self):
        history = cart_history(self.source, self.events.iloc[::-1])
        self.assertEqual(history.to_dict(), {'first': 0, 'second': 1, 'third': 1, 'separate': 0})

    def test_rejects_original_row_mismatch(self):
        self.events.loc[0, 'product_id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'original October row'):
            cart_history(self.source, self.events)

    def test_rejects_ambiguous_action_order(self):
        self.source.loc[0, 'sequence'] = 3
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            cart_history(self.source, self.events)


class SavedReceiptTest(unittest.TestCase):
    def setUp(self):
        self.sample = {'version': 'test', 'basis_points': 200, 'users': 2, 'user_list_sha256': 'roster',
                       'input_version': 'inputs', 'label_version': 'labels'}
        self.splits = {'training': {'rows': 4}}
        self.receipt = {'sample': dict(self.sample), 'input_version': 'inputs', 'label_version': 'labels',
                        'training_executed': True, 'mode': 'offline_training', 'training_code': {'git_commit': 'a' * 40},
                        'preparation_sha256': 'prep', 'splits': self.splits}

    def validate(self, reference=False):
        validate_saved_model(self.receipt, self.sample, self.splits, reference, 'prep')

    def test_matched_candidate(self):
        self.validate()

    def test_reference_requires_explicit_mode(self):
        del self.receipt['training_code']
        with self.assertRaisesRegex(ValueError, 'completed 177'):
            self.validate()
        self.validate(reference=True)

    def test_rejects_different_splits_and_different_roster(self):
        self.receipt['splits'] = {'training': {'rows': 3}}
        with self.assertRaisesRegex(ValueError, 'inputs differ'):
            self.validate()
        self.receipt['sample']['user_list_sha256'] = 'different'
        with self.assertRaisesRegex(ValueError, 'roster differ'):
            self.validate(reference=True)


class CouponTableTest(unittest.TestCase):
    def test_same_time_first_coupon_is_independent_of_delivery_order(self):
        base = dict(session_id='s', event_time_utc='2019-10-27T00:00:00Z', sequence=1, label=1, cart_count=1)
        rows = [dict(base, prediction_id='later', seq=3), dict(base, prediction_id='first', seq=1),
                dict(base, prediction_id='boundary', seq=2)]
        by_id = {'first': .1, 'boundary': .3, 'later': .29}
        for order in (rows, list(reversed(rows))):
            with self.subTest(first=order[0]['prediction_id']), TemporaryDirectory() as directory:
                scores = [by_id[row['prediction_id']] for row in order]
                result = evaluate(order, {'logistic': by_id}, cart_rates_without_with=(.05, .3))
                folder = Path(directory)
                write_tables(folder, order, {'logistic': scores}, result, id_column='event_id')
                with (folder / 'first_coupon_targets.csv').open(encoding='utf-8') as stream:
                    targets = list(csv.DictReader(stream))
                self.assertEqual([row['event_id'] for row in targets], ['first'])
                self.assertEqual(targets[0]['occurred_at'], base['event_time_utc'])
                self.assertNotIn('event_time_utc', targets[0])
                self.assertEqual(float(targets[0]['probability']), .1)
                self.assertEqual(result['models']['logistic']['coupon']['mean_probability'], .1)
