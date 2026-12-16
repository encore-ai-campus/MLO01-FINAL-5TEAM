"""File preparation contracts; no training, source truth generation or external I/O."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

from ml.retraining.official_inputs import artifact, check_purchase, join_sessions, native_purchase_rows, periods, prepare, purchase_rows


class OfficialInputsTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2019, 11, 1, tzinfo=timezone.utc)
        self.windows = {'training': (self.start, self.start + timedelta(days=20)),
            'validation': (self.start + timedelta(days=20), self.start + timedelta(days=26)),
            'evaluation': (self.start + timedelta(days=26), self.start + timedelta(days=29))}
        events, sessions = [], []
        for day in (1, 21, 27):
            for bought in (False, True):
                begin = self.start.replace(day=day, hour=2 if bought else 1)
                user = str(day * 10 + bought)
                first = len(events)
                session = 'month:' + str(first)
                for offset, kind in enumerate(['view', 'view', 'cart'] + (['purchase'] if bought else [])):
                    seq = len(events)
                    events.append({'event_id': 'month:' + str(seq), 'source': 'month', 'event_seq': seq,
                        'event_time': begin + timedelta(seconds=offset), 'event_type': kind,
                        'user_id': user, 'product_id': 10 + offset, 'category_id': None,
                        'category_code': None, 'brand': None, 'price': 0., 'user_session': 'raw-' + user})
                end = events[-1]['event_time']
                sessions.append({'source': 'replay', 'replay_run_id': 'provided-month', 'session_id': session,
                    'user_id': user, 'started_at_utc': begin, 'last_event_at_utc': end,
                    'ended_at_utc': end + timedelta(minutes=30),
                    'first_purchase_at_utc': end if bought else None,
                    'confirmed_at_utc': end + timedelta(minutes=30, seconds=1),
                    'complete_before_utc': self.start + timedelta(days=30), 'event_count': len(events) - first,
                    'purchased': bought})
        self.events, self.sessions = pd.DataFrame(events), pd.DataFrame(sessions)
        self.spec = {key + '_period_utc': [t.isoformat() for t in times] for key, times in self.windows.items()}

    def selected(self):
        events, truth = join_sessions(self.events, self.sessions)
        return list(purchase_rows(events, truth, self.windows))

    def test_source_ids_truth_and_missing_metadata_are_preserved(self):
        original = self.events.copy(deep=True)
        rows = self.selected()
        self.assertEqual(len(rows), 18)
        self.assertEqual({split for split, _ in rows}, set(self.windows))
        for _, row in rows:
            self.assertIn(row['event_id'], set(self.events.event_id))
            self.assertIn(row['session_id'], set(self.sessions.session_id))
            self.assertEqual(row['source_replay_run_id'], 'provided-month')
            self.assertEqual(row['price'], 0.)  # Raw input; the chosen model preprocessor applies its price policy.
            self.assertIsNone(row['brand'])
        pd.testing.assert_frame_equal(self.events, original)

    def test_shared_sequence_function_rebuilds_every_prepared_row(self):
        from libs.features.purchase_sequence import sequence_inputs, FEATURE_NAMES
        for _, row in self.selected():
            history = self.events[self.events.user_id.eq(row['user_id']) & self.events.event_seq.le(row['sequence'])]
            actions = [{'event_id': r.event_id, 'event_time_utc': r.event_time.isoformat(),
                        'sequence': int(r.event_seq), 'seq': i + 1, 'event_type': r.event_type,
                        'product_id': str(r.product_id)} for i, r in enumerate(history.itertuples())]
            rebuilt = sequence_inputs(actions[-5:], event_time=row['event_time_utc'].isoformat(),
                                      sequence=row['sequence'], event_id=row['event_id'])
            self.assertEqual({key: row[key] for key in FEATURE_NAMES}, rebuilt)

    def test_confirmation_at_window_end_is_excluded(self):
        self.sessions.loc[self.sessions.started_at_utc.dt.day.eq(27), 'confirmed_at_utc'] = self.windows['evaluation'][1]
        self.assertNotIn('evaluation', {split for split, _ in self.selected()})

    def test_first_purchase_and_later_actions_never_become_purchase_features(self):
        rows = self.selected()
        purchases = set(self.events.loc[self.events.event_type.eq('purchase'), 'event_id'])
        self.assertFalse(purchases & {row['event_id'] for _, row in rows})

    def test_large_category_ids_and_missing_brand_are_not_filled_or_rounded(self):
        category = 2053013555631882655
        self.events['category_id'] = pd.Series([category] + [None] * (len(self.events)-1), dtype=object)
        rows = self.selected()
        found = {row['event_id']: row for _, row in rows}
        self.assertEqual(found['month:0']['category_id'], str(category))
        self.assertIsNone(found['month:1']['category_id'])
        self.assertIsNone(found['month:1']['brand'])

    def test_wrong_truth_user_session_count_or_position_stops(self):
        for column, value in [('user_id', 'wrong'), ('event_count', 400), ('session_id', 'invented')]:
            bad = self.sessions.copy(deep=True)
            bad.loc[0, column] = value
            with self.subTest(column=column), self.assertRaises(ValueError):
                join_sessions(self.events, bad)
        bad = self.events.copy(deep=True)
        bad.loc[0, 'event_id'] = 'not-original'
        with self.assertRaisesRegex(ValueError, 'source position'):
            join_sessions(bad, self.sessions)

    def test_overlapping_and_reserved_periods_stop(self):
        periods(self.spec)
        for change in ({'validation_period_utc': self.spec['training_period_utc']},
                       {'evaluation_period_utc': ['2019-12-01T00:00:00Z', '2019-12-04T00:00:00Z']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                periods({**self.spec, **change})

    def test_changed_source_bytes_and_invalid_session_close_are_rejected(self):
        from ml.conversion_model.storage import digest
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'given-file'
            path.write_bytes(b'given-source')
            ref = {'path': str(path), 'sha256': digest(path)}
            artifact(ref)
            path.write_bytes(b'changed-source')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                artifact(ref)
        bad = self.sessions.copy(deep=True)
        bad.loc[0, 'ended_at_utc'] -= timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, '30-minute'):
            join_sessions(self.events, bad)

    def test_write_read_native_encoding_without_fit_and_preserve_existing_output(self):
        with TemporaryDirectory() as folder, patch('ml.retraining.official_inputs.read_sources',
                return_value=(self.events, self.sessions, {'version': 'test-only'}, {})), \
                patch('ml.conversion_model.models.logistic.training.fit.fit_logistic', side_effect=AssertionError('No fitting')):
            target = Path(folder) / 'prepared'
            result = prepare(self.spec, target)
            self.assertFalse(result['trained'] or result['ready_for_worker'])
            self.assertEqual(result['normalized_events']['rows'], len(self.events))
            for split in self.windows:
                self.assertEqual(result['purchase'][split]['rows'], 6)
                self.assertEqual(result['purchase'][split]['purchase_sessions'], 1)
                self.assertEqual(result['purchase'][split]['nonpurchase_sessions'], 1)
            before = (target / 'preparation.json').read_bytes()
            with self.assertRaises(ValueError):
                prepare(self.spec, target)
            self.assertEqual((target / 'preparation.json').read_bytes(), before)

    def native_fixture(self):
        from ml.conversion_model.storage import digest
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch('ml.retraining.official_inputs.read_sources',
                               return_value=(self.events, self.sessions, {'version': 'test-only'}, {})))
        folder = root / 'prepared'
        prepare(self.spec, folder)
        report = folder / 'preparation.json'
        return folder, {'path': str(report), 'sha256': digest(report)}

    def test_native_trial_rows_retain_order_scope_and_confirmations_without_fit(self):
        from ml.conversion_model.models.logistic.model import matrix
        from ml.conversion_model.evaluation.session_order import ordered_predictions
        with patch('ml.conversion_model.models.logistic.training.fit.fit_logistic', side_effect=AssertionError('No fit')):
            _, ref = self.native_fixture()
            rows = list(native_purchase_rows(self.spec, ref))
            self.assertEqual(len(rows), 18)
            for split in self.windows:
                selected = [r for key, r in rows if key == split]
                self.assertEqual(matrix(selected).shape, (6, 23))
                ordered_predictions([{**r, 'prediction_id': r['event_id'], 'sequence': r['source_record']}
                                     for r in selected], session_field='visit_id', source_field='sequence')
                self.assertEqual({r['label'] for r in selected}, {0, 1})
                self.assertTrue(all(r['logistic_valid'] and r['lightgbm_valid'] for r in selected))
                self.assertTrue(all(r['row_origin'] == 'official_event_anchor_with_supplied_session_truth' for r in selected))
            checked = check_purchase(self.spec, ref)
            self.assertFalse(checked['ready_for_worker'] or checked['worker_quality_gate_checked'] or checked['trained'])
            self.assertTrue(all(v['rows'] == 6 for v in checked['splits'].values()))

    def test_rehashed_wrong_features_or_truth_and_surplus_rows_are_rejected(self):
        import json
        import pyarrow as pa
        import pyarrow.parquet as pq
        from ml.conversion_model.storage import digest
        for mode in ('feature', 'truth', 'extra', 'missing', 'order', 'counts', 'path'):
            with self.subTest(mode=mode):
                folder, ref = self.native_fixture()
                path = folder / 'training.parquet'
                table = pq.read_table(path)
                rows = table.to_pylist()
                report_path = Path(ref['path'])
                report = json.loads(report_path.read_bytes())
                if mode == 'feature':
                    rows[0]['sequence_actions'] = 4
                elif mode == 'truth':
                    rows[0]['label'] = 1 - rows[0]['label']
                elif mode == 'extra':
                    rows.append(rows[-1])
                elif mode == 'missing':
                    rows.pop()
                elif mode == 'order':
                    rows.reverse()
                elif mode == 'counts':
                    report['purchase']['training']['rows'] += 1
                else:
                    report['purchase']['training']['file'] = '../training.parquet'
                pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), path)
                report['purchase']['training']['sha256'] = digest(path)
                report_path.write_text(json.dumps(report), encoding='utf-8')
                ref['sha256'] = digest(report_path)
                with self.assertRaises(ValueError):
                    check_purchase(self.spec, ref)

    def test_native_check_rejects_unpinned_period_sample_and_changed_report(self):
        import json
        from ml.conversion_model.storage import digest
        folder, ref = self.native_fixture()
        path = Path(ref['path'])
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            check_purchase(self.spec, ref)
        path.write_bytes(original)
        for key in ('sample', 'periods_utc'):
            report = json.loads(original)
            report[key] = {}
            path.write_text(json.dumps(report), encoding='utf-8')
            ref['sha256'] = digest(path)
            with self.assertRaises(ValueError):
                check_purchase(self.spec, ref)

    def test_input_changes_during_native_iteration_are_rejected_at_completion(self):
        _, ref = self.native_fixture()
        rows = native_purchase_rows(self.spec, ref)
        next(rows)
        path = Path(ref['path'])
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'changed during'):
            list(rows)


if __name__ == '__main__':
    unittest.main()
