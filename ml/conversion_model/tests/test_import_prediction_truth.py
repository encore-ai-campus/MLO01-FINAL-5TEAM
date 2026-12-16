import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    pa = None

from ml.conversion_model.data_prep.import_prediction_truth import import_truth


@unittest.skipUnless(pa, 'Parquet import runs in the PyArrow worker')
class ImportTruthTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path, self.output, self.extra = (base / name for name in ('labels.parquet', 'truth.jsonl', 'times.jsonl'))
        self.closed = datetime(2019, 10, 10, 12, tzinfo=timezone.utc)
        self.row = dict(source='replay', replay_run_id='r1', prediction_id='p', visit_id='s', user_id='u',
                        status='final', label=1, reason=None, visit_closed_at=self.closed)
        self.confirm = dict(source='replay', replay_run_id='r1', prediction_id='p', session_id='s', user_id='u',
                            confirmed_at_utc=(self.closed + timedelta(seconds=1)).isoformat())

    def labels(self, *rows):
        pq.write_table(pa.Table.from_pylist(list(rows)), self.path)

    def test_only_verified_availability_confirms_one_replay(self):
        self.labels(self.row, dict(self.row, prediction_id='missing'), dict(self.row, replay_run_id='r2'),
                    dict(self.row, prediction_id='late', status='excluded', label=None, reason='late_event'))
        self.extra.write_text(json.dumps(self.confirm), encoding='utf-8')
        report = import_truth(self.path, 'r1', self.output, self.extra)
        self.assertEqual(report['states'], {'confirmed': 1, 'pending': 1, 'excluded': 1})
        ok, pending, late = [json.loads(line) for line in self.output.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(ok['confirmed_at_utc'], self.confirm['confirmed_at_utc'])
        self.assertEqual(ok['session_id'], 's')
        self.assertIsNone(pending['label'])
        self.assertNotIn('confirmed_at_utc', pending)
        self.assertEqual(late['reason'], 'late_event')
        with self.assertRaises(FileExistsError):
            import_truth(self.path, 'r1', self.output)

    def test_mismatches_never_publish_partial_output(self):
        for changes in ({'confirmed_at_utc': self.closed.isoformat()}, {'session_id':'wrong'},
                        {'prediction_id':'unknown'}, {'user_id':'another-user'}):
            with self.subTest(changes=changes):
                self.labels(self.row)
                self.extra.write_text(json.dumps(dict(self.confirm, **changes)), encoding='utf-8')
                with self.assertRaises(ValueError):
                    import_truth(self.path, 'r1', self.output, self.extra)
                self.assertFalse(self.output.exists())
        self.labels(self.row, self.row)
        with self.assertRaisesRegex(ValueError, 'Duplicate prediction'):
            import_truth(self.path, 'r1', self.output)
        self.assertFalse(self.output.exists())

    def test_same_row_confirmation_and_sidecar_must_agree(self):
        self.labels(dict(self.row, confirmed_at_utc=self.closed+timedelta(seconds=2)))
        self.extra.write_text(json.dumps(self.confirm), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Conflicting confirmation'):
            import_truth(self.path, 'r1', self.output, self.extra)
        self.assertEqual(import_truth(self.path, 'r1', self.output)['states'], {'confirmed':1})

    def test_actual_snapshot_is_required_and_test_rows_never_publish(self):
        valid = dict(self.row, fixture_only=False, snapshot_id='snapshot-r1',
                     confirmed_at_utc=self.closed+timedelta(seconds=1))
        for change in ({'fixture_only':True}, {'fixture_only':None},
                       {'snapshot_id':'wrong'}, {'snapshot_id':None}):
            self.labels(valid, dict(valid, prediction_id='bad', **change))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'fixture_only|snapshot_id'):
                import_truth(self.path, 'r1', self.output, expected_snapshot_id='snapshot-r1')
            self.assertFalse(self.output.exists())
        self.labels(dict(valid, fixture_only=0))
        with self.assertRaisesRegex(ValueError, 'fixture_only'):
            import_truth(self.path, 'r1', self.output, expected_snapshot_id='snapshot-r1')
        self.assertFalse(self.output.exists())
        self.labels(valid, dict(valid, replay_run_id='other', fixture_only=True, snapshot_id='other'))
        result = import_truth(self.path, 'r1', self.output, expected_snapshot_id='snapshot-r1')
        self.assertEqual(result['states'], {'confirmed':1})
        self.assertEqual(result['snapshot_id'], 'snapshot-r1')
        self.assertIs(result['fixture_only'], False)

    def test_processing_boundary_is_not_truth_availability(self):
        self.labels(dict(self.row, complete_before_utc=self.closed+timedelta(hours=1),
                         fixture_only=False, snapshot_id='snapshot-r1'))
        result = import_truth(self.path, 'r1', self.output, expected_snapshot_id='snapshot-r1')
        self.assertEqual(result['states'], {'pending':1})
        self.assertNotIn('confirmed_at_utc', json.loads(self.output.read_text(encoding='utf-8')))

    def test_confirmation_rows_require_the_actual_requested_snapshot(self):
        snapshot = 'snapshot-r1'
        self.labels(dict(self.row, fixture_only=False, snapshot_id=snapshot))
        valid = dict(self.confirm, fixture_only=False, snapshot_id=snapshot)
        changes = [{'fixture_only': value} for value in (True, None, 0, 'false')]
        changes += [{'snapshot_id': value} for value in ('other', None, '')]
        for change in changes:
            self.extra.write_text(json.dumps(dict(valid, **change)), encoding='utf-8')
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'fixture_only|snapshot_id'):
                import_truth(self.path, 'r1', self.output, self.extra, expected_snapshot_id=snapshot)
            self.assertFalse(self.output.exists())
        for field in ('fixture_only', 'snapshot_id'):
            row = {key: value for key, value in valid.items() if key != field}
            self.extra.write_text(json.dumps(row), encoding='utf-8')
            with self.subTest(missing=field), self.assertRaisesRegex(ValueError, 'fixture_only|snapshot_id'):
                import_truth(self.path, 'r1', self.output, self.extra, expected_snapshot_id=snapshot)
            self.assertFalse(self.output.exists())
        # Other replay runs are not consumed, just as in the labels Parquet.
        foreign = dict(valid, replay_run_id='other', snapshot_id='other', fixture_only=True)
        self.extra.write_text('\n'.join(map(json.dumps, (foreign, valid))) + '\n', encoding='utf-8')
        result = import_truth(self.path, 'r1', self.output, self.extra, expected_snapshot_id=snapshot)
        self.assertEqual(result['states'], {'confirmed': 1})
        self.assertEqual(json.loads(self.output.read_text(encoding='utf-8'))['confirmed_at_utc'],
                         valid['confirmed_at_utc'])

    def test_later_invalid_confirmation_never_publishes_partial_truth(self):
        self.labels(dict(self.row, fixture_only=False, snapshot_id='snapshot-r1'),
                    dict(self.row, prediction_id='p2', fixture_only=False, snapshot_id='snapshot-r1'))
        valid = dict(self.confirm, fixture_only=False, snapshot_id='snapshot-r1')
        invalid = dict(valid, prediction_id='p2', fixture_only=True)
        self.extra.write_text('\n'.join(map(json.dumps, (valid, invalid))) + '\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'fixture_only'):
            import_truth(self.path, 'r1', self.output, self.extra, expected_snapshot_id='snapshot-r1')
        self.assertFalse(self.output.exists())

    def test_imported_unresolved_visit_does_not_block_other_predictions(self):
        from ml.conversion_model.data_prep.team_data import TeamSnapshot, load_samples
        from ml.conversion_model.tests.test_october_training import fixture

        folder = self.path.parent / 'snapshot'
        sample = load_samples(fixture(folder))[200]
        def first(table):
            return json.loads((folder / (table + '.jsonl')).read_text(encoding='utf-8').splitlines()[0])
        def write(table, rows):
            (folder / (table + '.jsonl')).write_text(''.join(json.dumps(row) + '\n' for row in rows),
                                                     encoding='utf-8')
        visit, observed, truth = first('visits'), first('observations'), first('truth')
        write('visits', [visit])
        scope = ('replay', truth['replay_run_id'])
        missing = dict(observed, prediction_id='p-missing', session_id='unresolved-session')
        write('observations', [observed, missing, dict(missing, prediction_id='p-retry')])
        final = dict(self.row, replay_run_id=scope[1], prediction_id=truth['prediction_id'],
                     visit_id=visit['session_id'], user_id=visit['user_id'],
                     visit_closed_at=datetime.fromisoformat(visit['ended_at_utc']), label=truth['label'])
        pending = dict(final, prediction_id='p-missing', visit_id='unresolved-session',
                       status='pending', label=None, reason='visit_not_found', visit_closed_at=None)
        self.labels(final, pending, dict(pending, prediction_id='p-retry'), dict(pending, prediction_id='p-no-observation'))
        self.extra.write_text(json.dumps(truth), encoding='utf-8')
        (folder / 'truth.jsonl').unlink()
        import_truth(self.path, scope[1], folder / 'truth.jsonl', self.extra)
        snapshot = TeamSnapshot.load(folder)
        begin = datetime(2019, 10, 1, tzinfo=timezone.utc)
        rows, counts = snapshot.rows(sample, begin, begin+timedelta(days=4), scope=scope)
        self.assertEqual([row['event_id'] for row in rows], [truth['prediction_id']])
        self.assertEqual(counts['status_counts'], {'confirmed':1, 'visit_not_found':2})
        self.assertEqual(counts['pending_visits'], 1)
        self.assertEqual(snapshot.pending_quality(sample, begin, scope=scope)['unknown_activity_visits'], 1)
        self.assertEqual(snapshot.pending_quality(sample, begin, scope=('replay','other'))['unknown_activity_visits'], 0)
        dangling = dict(source=scope[0], replay_run_id=scope[1], prediction_id='p-missing',
                        session_id=missing['session_id'], user_id=missing['user_id'], status='pending',
                        reason='visit_not_found', label=None)
        for change in ({'label':1}, {'status':'confirmed'}, {'source':'web'}, {'session_id':'wrong'},
                       {'user_id':'wrong'}, {'replay_run_id':'other'}, {'confirmed_at_utc':truth['confirmed_at_utc']},
                       {'status':'excluded','reason':'late_event'}):
            with self.subTest(change=change):
                write('truth', [dict(dangling, **change)])
                with self.assertRaises(ValueError):
                    TeamSnapshot.load(folder)
