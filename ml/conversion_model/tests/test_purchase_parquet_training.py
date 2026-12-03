"""Exercise the handoff-to-fit boundary without fitting a model."""

import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from libs.features.purchase_sequence import FEATURE_NAMES
from ml.conversion_model.data_prep.purchase_parquet import SOURCE, encode_rows
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, SCHEMAS, matrix
from ml.conversion_model.storage import digest, read_json, staging_directory, write_json
from ml.conversion_model.workflows import train_purchase_parquet as trainer
from ml.conversion_model.workflows.train_october import DEFAULT_CONFIG, PERIODS


class PurchaseParquetTests(unittest.TestCase):
    def synthetic_model(self):
        scaled, columns = SCHEMAS[MODEL_FORMAT]
        return {'version': MODEL_FORMAT, 'scaled_columns': scaled, 'columns': columns,
                'mean': [0] * len(scaled), 'scale': [1] * len(scaled),
                'coefficients': [0] * len(columns), 'intercept': -2.}

    def setUp(self):
        stage = staging_directory(Path.cwd())
        self.root = stage.__enter__()
        self.addCleanup(stage.__exit__, None, None, None)
        config = read_json(DEFAULT_CONFIG)
        self.rows = []
        self.prep = {'scope': 'offline_input_preparation_only', 'purchase': {'splits': {}}}
        for period in PERIODS:
            start = pd.Timestamp(config[period][0])
            part = []
            for index, label in enumerate((1, 0)):
                event_id = f'{period}-{index}'
                t = start + pd.Timedelta(minutes=index)
                part.append({'event_id': event_id, 'session_id': event_id, 'user_id': str(index),
                             'product_id': str(index), 'event_time_utc': t, 'sequence': index,
                             'sequence_actions': 1, 'same_product_view_run': 1, 'product_switch_rate': 0.,
                             'returned_to_product': 0, 'last_pair': 'start', 'product_pattern': 'A',
                             'label_status': 'confirmed', 'label_reason': None, 'label': label,
                             'label_available_at_utc': t + pd.Timedelta(seconds=2)})
            self.rows.extend(part)
            name = period.removesuffix('_period_utc') + '.parquet'
            pq.write_table(pa.Table.from_pylist(part), self.root / name)
            self.prep['purchase']['splits'][period] = {'utc': config[period], 'output': name,
                'sha256': digest(self.root / name), 'selected': 2, 'positive_rows': 1, 'sessions': 2, 'positive_sessions': 1}
        pq.write_table(pa.table({'user_id': [0, 1]}), self.root / 'users.parquet')
        self.prep['official_list_sha256'] = digest(self.root / 'users.parquet')
        month = self.root / 'month.parquet'
        pq.write_table(pa.Table.from_pylist([
            {'event_id': row['event_id'], 'event_time': row['event_time_utc'],
             'user_id': row['user_id'], 'product_id': row['product_id'], 'source_row': row['sequence'],
             'event_type': 'view' if row['label'] else 'cart'} for row in self.rows]), month)
        self.october = {'file': month.name, 'sha256': digest(month)}
        self.sample = self.root / 'manifest.json'
        write_json(self.sample, {'user_file': {'file': 'users.parquet', 'sha256': self.prep['official_list_sha256']},
                                 'complete': True, 'modulus': 50, 'sample_users': 2, 'months': [self.october]})
        self.identity = self.root / 'versioned.json'
        (self.root / 'users.txt').write_bytes(b'0\n1\n')
        write_json(self.identity, {'version': 'fixture', 'source_bundle': {'manifest_sha256': digest(self.sample),
                   'user_file_sha256': self.prep['official_list_sha256']}, 'tiers': [
                   {'users_file': 'users.txt', 'basis_points': 200, 'users': 2,
                    'user_list_sha256': digest(self.root / 'users.txt')}]})
        self.zip = self.root / 'handoff.zip'
        self.save_source()

    def save_source(self):
        table = pa.Table.from_pylist(self.rows)
        rate = 'product_switch_rate'
        table = table.set_column(table.schema.get_field_index(rate), rate, table[rate].cast(pa.float32()))
        buffer = pa.BufferOutputStream()
        pq.write_table(table, buffer)
        payload = buffer.getvalue().to_pybytes()
        receipt = {'file': SOURCE, 'sha256': hashlib.sha256(payload).hexdigest(), 'rows': len(self.rows)}
        self.prep['parquet_receipts'] = [receipt]
        self.prep['purchase']['rows'] = len(self.rows)
        with ZipFile(self.zip, 'w') as archive:
            archive.writestr(SOURCE, payload)
            archive.writestr('verification.json', json.dumps({'input_version': 'sequence-input-v1',
                'label_version': 'purchase-label-v3', 'purchase_feature_order': list(FEATURE_NAMES),
                'october_label_counts': {'confirmed_0': 3, 'confirmed_1': 3, 'awaiting_visit_close': 0,
                                         'insufficient_history': 0},
                'common_input': {'october': self.october}, 'files': [receipt]}))
        write_json(self.root / 'preparation.json', self.prep)

    def run_check(self):
        return trainer.run(DEFAULT_CONFIG, self.sample, self.zip, self.root, version_manifest=self.identity, check_only=True)

    def test_check_and_fit_receive_the_same_train_and_validation_rows(self):
        with patch.object(trainer, 'fit_logistic', side_effect=AssertionError('fit called during check')):
            report = self.run_check()
        self.assertFalse(report['training_executed'])
        self.assertEqual(report['splits'][PERIODS[2]]['matrix_shape'], [2, 23])
        self.assertFalse(list(self.root.glob('logistic.json')))
        stop = RuntimeError('inspected inputs at fit boundary')
        with (patch.object(trainer, 'training_code', return_value={'git_commit': 'a' * 40}),
              patch.object(trainer, 'fit_logistic', side_effect=stop) as fit,
              self.assertRaisesRegex(RuntimeError, 'fit boundary')):
            trainer.run(DEFAULT_CONFIG, self.sample, self.zip, self.root, version_manifest=self.identity,
                        check_only=False, output=self.root / 'candidate')
        train_x, train_y, valid_x, valid_y, _ = fit.call_args.args
        for period, values, labels in ((PERIODS[0], train_x, train_y), (PERIODS[1], valid_x, valid_y)):
            self.assertEqual(hashlib.sha256(values).hexdigest(), report['splits'][period]['matrix_sha256'])
            self.assertEqual(hashlib.sha256(labels).hexdigest(), report['splits'][period]['labels_sha256'])
        self.assertFalse((self.root / 'candidate').exists())

    def test_encoder_uses_model_feature_order_and_preserves_repeated_rows(self):
        a = self.rows[0]
        b = dict(a, sequence_actions=2, same_product_view_run=0, last_pair='view_cart_other',
                 product_pattern='AB', product_switch_rate=1.)
        self.assertTrue(np.array_equal(encode_rows(pd.DataFrame([b, a, b])), matrix([b, a, b])))

    def test_rejects_checksum_and_changed_order_even_when_checksum_updated(self):
        path = self.root / 'training.parquet'
        pq.write_table(pq.read_table(path).take([1, 0]), path)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.run_check()
        self.prep['purchase']['splits'][PERIODS[0]]['sha256'] = digest(path)
        write_json(self.root / 'preparation.json', self.prep)
        with self.assertRaisesRegex(ValueError, 'order'):
            self.run_check()

    def test_rejects_available_at_window_end(self):
        self.rows[0]['label_available_at_utc'] = pd.Timestamp('2019-10-21T00:00:00Z')
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'row count'):
            self.run_check()

    def test_rejects_ambiguous_source_order(self):
        self.rows[1].update(session_id=self.rows[0]['session_id'], event_time_utc=self.rows[0]['event_time_utc'],
                            sequence=self.rows[0]['sequence'])
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'event order'):
            self.run_check()

    def test_rejects_noninteger_sequence_and_nonstring_ids(self):
        for change, message in (({'sequence': 0.5}, 'integer source sequence'),
                                ({'event_id': 1}, 'string event')):
            with self.subTest(change=change):
                # Use the same Arrow type throughout the column to expose a valid but wrong schema.
                key = next(iter(change))
                old = [row[key] for row in self.rows]
                for i, row in enumerate(self.rows):
                    row[key] = float(i) + .5 if key == 'sequence' else i
                self.save_source()
                with self.assertRaisesRegex(ValueError, message):
                    self.run_check()
                for row, value in zip(self.rows, old, strict=True):
                    row[key] = value

    def test_rejects_nonfuture_truth_and_conflicting_session_labels(self):
        self.rows[0]['label_available_at_utc'] = self.rows[0]['event_time_utc']
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'truth'):
            self.run_check()
        self.rows[0]['label_available_at_utc'] += pd.Timedelta(seconds=2)
        self.rows[1].update(session_id=self.rows[0]['session_id'], user_id=self.rows[0]['user_id'])
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'truth'):
            self.run_check()

    def test_rejects_small_rate_drift_even_if_reencoded_checksum_matches(self):
        path = self.root / 'training.parquet'
        table = pq.read_table(path)
        pq.write_table(table.set_column(table.schema.get_field_index('product_switch_rate'), 'product_switch_rate',
                                       pa.array([1e-12, 0.])), path)
        self.prep['purchase']['splits'][PERIODS[0]]['sha256'] = digest(path)
        write_json(self.root / 'preparation.json', self.prep)
        with self.assertRaisesRegex(ValueError, 'switch rates'):
            self.run_check()

    def test_rejects_wrong_user(self):
        self.rows[0]['user_id'] = 'outsider'
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'Unknown user'):
            self.run_check()

    def test_rejects_unknown_label_status_and_receipt_count_mismatch(self):
        self.rows[0].update(label_status='panding', label=None, label_available_at_utc=None,
                            label_reason='awaiting_visit_close')
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'label status'):
            self.run_check()
        self.rows[0]['label_status'] = 'pending'
        self.save_source()
        with self.assertRaisesRegex(ValueError, 'truth counts'):
            self.run_check()

    def test_rejects_receipt_for_another_source(self):
        self.prep['parquet_receipts'][0]['sha256'] = '0' * 64
        write_json(self.root / 'preparation.json', self.prep)
        with self.assertRaisesRegex(ValueError, 'receipts'):
            self.run_check()

    def test_existing_packager_reads_input_version_and_checked_sample_version(self):
        from ml.trial_registry import training_files

        report = self.run_check()
        self.assertEqual(report['sample']['version'], 'fixture')
        self.assertEqual(report['input_version'], 'sequence-input-v1')
        # Supply a previously saved model only to test the offline packaging interface.
        model = self.root / 'logistic.json'
        write_json(model, self.synthetic_model())
        report['files_sha256'] = {'logistic.json': digest(model)}
        write_json(self.root / 'report.json', report)
        receipt = {'sample_version': 'fixture', 'feature_version': report['input_version'],
                   'train_cutoff_time_utc': report['train_cutoff_at'], 'model_sha256': digest(model)}
        training_commit = report['training_code'].get('git_commit')
        if training_commit:
            receipt['code_version'] = training_commit
        files, settings = training_files('conversion_model', self.root, receipt, None)
        self.assertEqual(set(files), {'purchase.json'})
        self.assertEqual(settings, {'input_version': 'sequence-input-v1', 'coupon': [.1, .3]})
        with self.assertRaisesRegex(ValueError, 'training inputs'):
            training_files('conversion_model', self.root, dict(receipt, sample_version='different'), None)

    def test_rejects_versioned_list_from_another_sample(self):
        version = read_json(self.identity)
        (self.root / 'users.txt').write_bytes(b'0\n2\n')
        version['tiers'][0]['user_list_sha256'] = digest(self.root / 'users.txt')
        write_json(self.identity, version)
        with self.assertRaisesRegex(ValueError, 'membership'):
            self.run_check()

    def test_discards_unpublished_candidate_when_provenance_changes(self):
        def reuse_existing_model(train_x, train_y, valid_x, valid_y, model_path, **kwargs):
            write_json(model_path, self.synthetic_model())
            return read_json(model_path)

        destination = self.root / 'candidate'
        with (patch.object(trainer, 'training_code', side_effect=[{'git_commit': 'a' * 40}, {'git_commit': None}]),
              patch.object(trainer, 'fit_logistic', side_effect=reuse_existing_model),
              self.assertRaisesRegex(ValueError, 'changed before publishing')):
            trainer.run(DEFAULT_CONFIG, self.sample, self.zip, self.root, version_manifest=self.identity,
                        check_only=False, output=destination)
        self.assertFalse(destination.exists())

    def test_rejects_official_training_without_tracked_sources(self):
        with (patch.object(trainer, 'training_code', return_value={'git_commit': None}),
              self.assertRaisesRegex(ValueError, 'Git HEAD')):
            trainer.run(DEFAULT_CONFIG, self.sample, self.zip, self.root, version_manifest=self.identity,
                        check_only=False, output=self.root / 'candidate')

    def test_mock_fit_saved_reload_and_evaluation_keep_the_same_identity(self):
        import csv
        from ml.conversion_model.workflows.evaluate_purchase_parquet import evaluate_handoff

        def fit(train_x, train_y, valid_x, valid_y, path, **kwargs):
            write_json(path, self.synthetic_model())
            return read_json(path)

        model = self.root / 'candidate'
        with (patch.object(trainer, 'training_code', return_value={'git_commit': 'a' * 40}),
              patch.object(trainer, 'fit_logistic', side_effect=fit)):
            trained = trainer.run(DEFAULT_CONFIG, self.sample, self.zip, self.root, version_manifest=self.identity,
                                  check_only=False, output=model)
        self.assertEqual(trained['handoff_sha256'], digest(self.zip))
        self.assertEqual(trained['config_sha256'], digest(DEFAULT_CONFIG))
        self.assertEqual(trained['train_cutoff_at'], self.rows[1]['event_time_utc'].isoformat())
        self.assertNotIn('train_cutoff_time_utc', trained)
        self.assertTrue(trained['validation_predictions']['reload_exact'])
        output = self.root / 'evaluation'
        result = evaluate_handoff(self.sample, self.identity, self.zip, self.root, model, output, DEFAULT_CONFIG, False)
        self.assertFalse(result['training_performed_by_evaluator'])
        self.assertEqual(result['model_sha256'], trained['files_sha256']['logistic.json'])
        self.assertEqual(result['code_version'], 'a' * 40)
        self.assertEqual(result['metrics']['first_coupon_sessions'], 2)
        with (output / 'first_coupon_targets.csv').open(encoding='utf-8') as stream:
            targets = [r for r in csv.DictReader(stream) if r['model'] == 'logistic']
        self.assertEqual({r['event_id'] for r in targets}, {r['event_id'] for r in self.rows[-2:]})
        self.assertEqual({r['label'] for r in targets}, {'0', '1'})

    def test_mutated_handoff_during_fit_never_publishes(self):
        def fit(train_x, train_y, valid_x, valid_y, path, **kwargs):
            write_json(path, self.synthetic_model())
            with self.zip.open('ab') as stream:
                stream.write(b'changed')
            return read_json(path)

        destination = self.root / 'candidate'
        with (patch.object(trainer, 'training_code', return_value={'git_commit': 'a' * 40}),
              patch.object(trainer, 'fit_logistic', side_effect=fit),
              self.assertRaisesRegex(ValueError, 'changed before publishing')):
            trainer.run(DEFAULT_CONFIG, self.sample, self.zip, self.root, version_manifest=self.identity,
                        check_only=False, output=destination)
        self.assertFalse(destination.exists())

    def test_source_manifest_covers_parquet_input_and_trainer(self):
        recorded = trainer.training_code()
        for name in ('ml/conversion_model/data_prep/purchase_parquet.py',
                     'ml/conversion_model/workflows/train_purchase_parquet/__init__.py',
                     'ml/conversion_model/workflows/train_october.py'):
            self.assertIn(name, recorded['files_sha256'])
        self.assertEqual(len(recorded['source_sha256']), 64)
