import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from reco.prediction_labels import build_labels, classify, marked_late_visits, normalize_prediction


class PredictionLabelsTests(unittest.TestCase):
    def test_a_later_visit_purchase_never_labels_earlier_visit(self):
        def at(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc)

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'events.sqlite'
            with closing(sqlite3.connect(database)) as db, db:
                db.execute('CREATE TABLE events(event_id TEXT, ts INT, row_no INT, source TEXT, '
                           'user_id INT, item_id INT, action INT, category TEXT, brand TEXT, price REAL, raw_session TEXT)')
                db.executemany('INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
                    ('first', 100, 1, 'test', 7, 11, 0, 'cat', 'brand', 5, ''),
                    ('second', 2_000, 2, 'test', 7, 12, 0, 'cat', 'brand', 5, ''),
                    ('purchased', 2_010, 3, 'test', 7, 12, 2, 'cat', 'brand', 5, ''),
                    ('third', 6_000, 4, 'test', 7, 13, 0, 'cat', 'brand', 5, ''),
                    ('early-purchase', 6_010, 5, 'test', 7, 13, 2, 'cat', 'brand', 5, ''),
                ])
            visits = {}
            for name, start, end, closed, count, ids in [
                    ('first', 100, 100, 1901, 1, []), ('second', 2_000, 2_010, 3811, 2, [12]),
                    ('third', 6_000, 6_010, None, 2, None)]:
                visit_id = '7:' + name
                visits[visit_id] = {'visit_id': visit_id, 'user_id': 7, 'started_at': at(start),
                                    'last_event_at': at(end), 'closed_at': at(closed) if closed else None,
                                    'watermark': at(6_100), 'is_closed': closed is not None, 'event_count': count,
                                    'purchased_product_ids': ids, 'purchased': bool(ids) if closed else None}
            common = {'replay_run_id': 'test', 'log_type': 'prediction', 'source': 'replay',
                      'conversion_model_version': 'test', 'purchase_probability': .5, 'user_id': '7'}
            cases = [dict(common, request_id=None, log_id=name, prediction_id=name, session_id='7:' + name,
                          replay_time_utc=at(start).isoformat()) for name, start in
                     [('first', 100), ('second', 2_000), ('third', 6_000)]]
            rows = build_labels(cases, visits, database)
        self.assertEqual([row['label'] for row in rows], [0, 1, None])
        self.assertEqual([row['status'] for row in rows], ['final', 'final', 'pending'])
        self.assertEqual(rows[2]['reason'], 'visit_open')

    def test_strict_close_boundary_and_late_events(self):
        def at(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc)

        visit = {'user_id': 7, 'started_at': at(100), 'last_event_at': at(110),
                 'closed_at': at(1911), 'watermark': at(2000), 'is_closed': True}
        log = {'user_id': '7', 'source': 'replay'}
        for seconds in (1910, 1911):
            with self.subTest(seconds=seconds):
                result = classify(log, at(100), {**visit, 'complete_before_utc': at(seconds)}, [])
                self.assertEqual(result[:3], (None, 'pending', 'completion_boundary_not_past_close'))
        self.assertEqual(classify(log, at(100), {**visit, 'complete_before_utc': at(1912)}, [])[:3],
                         (0, 'final', None))
        purchase = type('Purchase', (), {'action': 2, 'ts': 110})()
        self.assertEqual(classify(log, at(100), visit, [purchase], has_late_events=True)[:3],
                         (None, 'excluded', 'late_event_in_visit'))
        records = [
            {'status': 'late', 'source': 'replay', 'replay_run_id': 'run-a', 'user_id': 7,
             'session_id': None, 'event_time': at(1910).isoformat()},
            {'judge_result': 'late', 'source': 'replay', 'replay_run_id': 'run-b', 'user_id': '7',
             'session_id': 'visit', 'event_time_utc': at(103)},
            {'status': 'late', 'source': 'replay', 'replay_run_id': 'outside', 'user_id': '7',
             'session_id': None, 'event_time_utc': at(1911)},
            {'status': 'duplicate', 'source': 'replay', 'replay_run_id': 'duplicate', 'user_id': '7',
             'session_id': 'visit', 'event_time_utc': at(103)},
        ]
        self.assertEqual(marked_late_visits({'visit': visit}, records),
                         {('run-a', 'visit'), ('run-b', 'visit')})

class PredictionColumnContractTests(unittest.TestCase):
    def test_current_columns_and_nullable_request(self):
        row = normalize_prediction(dict(log_id='p', prediction_id='p', request_id=None,
            replay_time_utc='2019-11-01T00:00:00Z', conversion_model_version='v2', purchase_probability=.7))
        self.assertIsNone(row['request_id'])
        self.assertEqual(row['conversion_model_version'], 'v2')
        self.assertEqual(row['purchase_probability'], .7)

    def test_legacy_names_still_read_when_current_is_absent(self):
        row=normalize_prediction(dict(replay_time='2019-11-01T00:00:00Z', model_version='v1', prediction_probability=.4))
        self.assertEqual(row['purchase_probability'], .4)
        self.assertEqual(row['conversion_model_version'], 'v1')

    def test_null_current_values_never_revive_legacy_values(self):
        row=normalize_prediction(dict(replay_time_utc='2019-11-01T00:00:00Z',
            conversion_model_version=None, model_version='stale', purchase_probability=None, prediction_probability=.9))
        self.assertIsNone(row['purchase_probability'])
        self.assertIsNone(row['conversion_model_version'])

    def test_historical_log_id_is_never_the_prediction_identity(self):
        row = normalize_prediction(dict(log_id='old-transport-id', prediction_id='prediction-id',
            replay_time_utc='2019-11-01T00:00:00Z'))
        self.assertEqual(row['prediction_id'], 'prediction-id')

    def test_missing_current_time_never_uses_old_time(self):
        with self.assertRaisesRegex(ValueError, 'TIME_REQUIRED'):
            normalize_prediction(dict(replay_time_utc=None, replay_time='2019-11-01T00:00:00Z'))
