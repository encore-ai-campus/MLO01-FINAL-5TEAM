"""Official 170 input, team reconstruction, provenance and saved-ranker regression tests."""
import importlib
from contextlib import closing, redirect_stdout
from io import StringIO
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from reco.core import FEATURES
from ml.rec_model import handoff_training as h, lineage, ranking_training, ranking_replay
from ml.rec_model.price_policy import PriceState
from ml.rec_model.price_inputs.team_handoff import read_batches
from ml.rec_model.price_inputs.team_training import prepare_team_training_context, prepare_team_training_request
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.tests.test_team_training_parity import fixture_event, MIDNIGHT, VISIBLE_BATCHES


def timestamp(day):
    return pd.Timestamp(f'2019-10-{day:02d}', tz='UTC')


def fixture(root, change=None):
    def parquet(frame):
        buf = pa.BufferOutputStream()
        pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), buf)
        return buf.getvalue().to_pybytes()

    events, candidates = [], []
    snapshot_files = {day: str(day).encode() for day in (8, 15, 22, 25)}
    digests = {day: sha256(payload).hexdigest() for day, payload in snapshot_files.items()}
    for day, split, cutoff in ((10, 'rank_train', 8), (26, 'validation', 25)):
        request_id = f'{day}-view'
        for offset, action in enumerate(('view', 'purchase')):
            events.append({'event_id': request_id if not offset else f'{day}-buy', 'user_id': 9, 'product_id': 7,
                           'event_type': action, 'event_time': timestamp(day), 'source': 'oct.csv',
                           'event_seq': day * 10 + offset})
        for i in reversed(range(100)):
            candidates.append({
                h.REQUEST: request_id, h.TIME: timestamp(day), 'request_source_file': 'oct.csv',
                'request_source_row': day * 10, 'user_id': '9', h.SESSION: request_id, 'split': split,
                'cf_cutoff_utc': timestamp(cutoff), 'cf_sha256': digests[cutoff], h.POSITION: i + 1, h.ITEM: str(i),
                **{f: np.float32(0) for f in FEATURES}, h.LABEL: int(i == 7),
            })
    events.append({**events[-1], 'event_id': 'coverage', 'event_type': 'view', 'event_seq': 300,
                   'event_time': timestamp(27)})
    rows = pd.DataFrame(candidates)
    if change:
        change(rows)
    raw = parquet(pd.DataFrame(events))
    (root/'oct.parquet').write_bytes(raw)
    users = parquet(pd.DataFrame({'user_id': [9]}))
    (root/'users.parquet').write_bytes(users)
    common = {'source': '2019-Oct.parquet', 'file': 'oct.parquet', 'sample_rows': len(events),
              'sample_users': 1, 'sha256': sha256(raw).hexdigest()}
    sample = root/'manifest.json'
    sample.write_text(json.dumps({'complete': True, 'modulus': 50, 'seed': 20261116,
                      'months': [common], 'user_file': {'file': 'users.parquet',
                      'sha256': sha256(users).hexdigest()}, 'sample_users': 1}), encoding='utf-8')
    ids = b'9\n'
    (root/'ids.txt').write_bytes(ids)
    identity = root/'identity.json'
    identity.write_text(json.dumps({'version': 'test-sample', 'source_bundle': {
        'manifest_sha256': sha256(sample.read_bytes()).hexdigest(),
        'user_file_sha256': sha256(users).hexdigest()}, 'tiers': [
        {'basis_points': 200, 'users_file': 'ids.txt', 'user_list_sha256': sha256(ids).hexdigest()}]}), encoding='utf-8')
    table = parquet(rows)
    meta = {'feature_order': FEATURES, 'feature_dtype': 'float32', 'price_policy': h.PRICE_POLICY,
            'files': [{'file': h.TABLE, 'rows': len(rows), 'sha256': sha256(table).hexdigest()}], 'common_input': common,
            'snapshots': [{'file': str(d), 'sha256': digests[d], 'cutoff': timestamp(d).isoformat(),
                           'support': {'cutoff_ts': timestamp(d).timestamp(), 'newest_event_ts': timestamp(d).timestamp()-1}}
                          for d in snapshot_files],
            'candidate_rows_per_split': dict.fromkeys(h.WINDOWS, 100),
            'query_plan': {s: {'selected_queries': 1} for s in h.WINDOWS}}
    archive = root/'170.zip'
    with ZipFile(archive, 'w') as bundle:
        bundle.writestr('verification.json', json.dumps(meta))
        bundle.writestr(h.TABLE, table)
        for d, payload in snapshot_files.items():
            bundle.writestr(str(d), payload)
    return archive, sample, identity


class HandoffTests(unittest.TestCase):
    def test_check_only_never_fits_or_writes_a_bundle(self):
        with TemporaryDirectory() as tmp, patch.object(ranking_training, 'fit_ranker') as fit:
            root = Path(tmp)
            inputs = fixture(root)
            before = set(root.iterdir())
            report = h.run_handoff(*inputs)
            self.assertFalse(report['training_executed'])
            self.assertIsNone(report['official_handoff_parity'])
            self.assertEqual(report['label_cutoff_at'], timestamp(25).isoformat())
            self.assertFalse(report['serving_loader_accepts_input_version'])
            self.assertEqual(report['bundle_scope'], 'input_validation_only')
            self.assertEqual(report['requests']['rank_train']['positives_for_fit'], 1)
            self.assertEqual(set(root.iterdir()), before)
            self.assertIsNone(report['training_input']['exporter_input_code_version'])
            fit.assert_not_called()

    def test_corruptions_rejected_before_fit(self):
        cases = [
            (lambda r: r.__setitem__(h.LABEL, 0), 'label differs'),
            (lambda r: r.__setitem__(h.POSITION, 1), 'candidate position'),
            (lambda r: r.__setitem__('cf_cutoff_utc', r[h.TIME]), 'snapshot'),
            (lambda r: r.__setitem__('session_id', 'bad'), 'Session or split'),
            (lambda r: r.__setitem__('price_distance', np.float32(-1)), 'price flag'),
            (lambda r: r.__setitem__('cf_rank', np.float64(1)), 'feature values'),
        ]
        with patch.object(ranking_training, 'fit_ranker') as fit:
            for change, message in cases:
                with self.subTest(message), TemporaryDirectory() as tmp:
                    inputs = fixture(Path(tmp), change)
                    with self.assertRaisesRegex(ValueError, message):
                        h.run_handoff(*inputs)
            fit.assert_not_called()

    def test_changed_official_file_and_wrong_receipt_fail(self):
        with TemporaryDirectory() as tmp:
            archive, sample, identity = fixture(Path(tmp))
            original = json.loads(identity.read_bytes())
            for field in (None, 'manifest_sha256', 'user_file_sha256'):
                version = original.copy()
                if field is None:
                    del version['source_bundle']
                else:
                    version['source_bundle'] = {**original['source_bundle'], field: '0'*64}
                identity.write_text(json.dumps(version), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'different official handoff'):
                    h.run_handoff(archive, sample, identity)
            identity.write_text(json.dumps(original), encoding='utf-8')
            (Path(tmp)/'oct.parquet').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Official file checksum'):
                h.run_handoff(archive, sample, identity)

    def test_training_requires_team_reconstruction_and_actual_commit(self):
        with patch.object(ranking_training, 'fit_ranker') as fit:
            with self.assertRaisesRegex(ValueError, 'team candidate reconstruction'):
                h.run_handoff(None, None, None, Path('unused'))
            with patch.object(h, 'training_code_receipt', return_value={'git_commit':None}):
                with self.assertRaisesRegex(ValueError, 'tracked Git commit'):
                    h.run_handoff(None, None, None, Path('unused'), team_events=Path('events'), interest_batches=Path('batches'))
            fit.assert_not_called()

    def test_team_arguments_and_batch_boundaries(self):
        with self.assertRaisesRegex(ValueError, 'supplied together'):
            h.run_handoff(None, None, None, team_events=Path('events'))
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'batches.json'
            for value in ([], [{'cutoff':MIDNIGHT,'available_at':MIDNIGHT-1}],
                          [{'cutoff':MIDNIGHT+1,'available_at':MIDNIGHT+1}],
                          [{'cutoff':MIDNIGHT,'available_at':MIDNIGHT}]*2):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError): read_batches(path)
            path.write_text(json.dumps([{'cutoff':MIDNIGHT,'available_at':MIDNIGHT}]))
            self.assertEqual(read_batches(path)[0], VISIBLE_BATCHES)

    def test_streaming_context_equals_request_reconstruction_and_excludes_future(self):
        rows = [fixture_event('a', MIDNIGHT-100, 101, 1, 'old'),
                fixture_event('b', MIDNIGHT+1, 102, 0, 'current', price=0.),
                fixture_event('c', MIDNIGHT+2, 103, 1, 'current'),
                fixture_event('future', MIDNIGHT+3, 104, 2, 'current')]
        config = h.load_policy()
        state = PriceState(config)
        history = list(iter_team_events(rows[:-1]))
        for event in history: state.observe(event)
        prior, streamed = prepare_team_training_context(state, history, history[-1], {},
            browser_purchases=(), interest_batches=VISIBLE_BATCHES)
        rebuilt_prior, rebuilt = prepare_team_training_request(rows, 'c', config, {},
            browser_purchases=(), interest_batches=VISIBLE_BATCHES)
        self.assertEqual(prior, rebuilt_prior)
        self.assertEqual(streamed['items'], rebuilt['items'])
        self.assertEqual(streamed['sources'], rebuilt['sources'])
        np.testing.assert_array_equal(streamed['features'], rebuilt['features'])
        self.assertNotIn(104, streamed['items'])

    def test_real_closed_event_index_rebuilds_selected_requests_without_training(self):
        with TemporaryDirectory() as tmp, patch.object(ranking_training, 'fit_ranker') as fit:
            root = Path(tmp); archive, sample, identity = fixture(root)
            events = pd.read_parquet(root/'oct.parquet')
            events.loc[events.event_id.isin(['26-view','26-buy']), 'product_id'] = 8
            events.loc[events.event_id.isin(['10-view','26-view']), 'event_type'] = 'cart'
            extra = []
            for day in (9,25):
                for item in range(101):
                    extra.append({'event_id':f'background-{day}-{item}', 'user_id':10,'product_id':item,
                                  'event_type':'purchase','event_time':timestamp(day),'source':'oct.csv',
                                  'event_seq':day*1000+item})
            events = pd.concat([events,pd.DataFrame(extra)],ignore_index=True)
            events.to_parquet(root/'oct.parquet',index=False)
            pd.DataFrame({'user_id':[9,10]}).to_parquet(root/'users.parquet',index=False)
            official = json.loads(sample.read_bytes())
            common = {**official['months'][0], 'sample_rows':len(events),'sample_users':2,
                      'sha256':h.checksum(root/'oct.parquet')}
            official.update(months=[common],sample_users=2)
            official['user_file']['sha256'] = h.checksum(root/'users.parquet')
            sample.write_text(json.dumps(official))
            ids = b'10\n9\n'; (root/'ids.txt').write_bytes(ids)
            version = json.loads(identity.read_bytes())
            version['tiers'][0]['user_list_sha256'] = sha256(ids).hexdigest()
            version['source_bundle'] = {'manifest_sha256':h.checksum(sample),
                                        'user_file_sha256':h.checksum(root/'users.parquet')}
            identity.write_text(json.dumps(version))
            with ZipFile(archive) as old:
                metadata = json.loads(old.read('verification.json'))
                table = pq.read_table(pa.BufferReader(old.read(h.TABLE))).to_pandas()
            table.loc[table['split'].eq('validation'),h.LABEL] = table.loc[table['split'].eq('validation'),h.ITEM].eq('8').astype(int)
            table['cf_sha256'] = sha256(b'{}').hexdigest()
            buffer = pa.BufferOutputStream(); pq.write_table(pa.Table.from_pandas(table,preserve_index=False),buffer)
            payload = buffer.getvalue().to_pybytes()
            metadata['common_input'] = common
            metadata['files'][0]['sha256'] = sha256(payload).hexdigest()
            for snapshot in metadata['snapshots']: snapshot['sha256'] = sha256(b'{}').hexdigest()
            with ZipFile(archive,'w') as bundle:
                bundle.writestr('verification.json',json.dumps(metadata))
                bundle.writestr(h.TABLE,payload)
                for snapshot in metadata['snapshots']: bundle.writestr(snapshot['file'],b'{}')
            db = root/'events.sqlite'
            with closing(sqlite3.connect(db)) as connection, connection:
                connection.execute('CREATE TABLE events (event_id TEXT, ts INTEGER, row_no INTEGER, source TEXT, user_id INTEGER, item_id INTEGER, action INTEGER, category TEXT, brand TEXT, price REAL, raw_session TEXT)')
                actions = {'view':0,'cart':1,'purchase':2}
                connection.executemany('INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)',[
                    (r.event_id,int(r.event_time.timestamp()),int(r.event_seq),r.source,int(r.user_id),
                     int(r.product_id),actions[r.event_type],'phone','maker',0. if r.product_id==0 else 100.,'')
                    for r in events.itertuples(index=False)])
            db.with_suffix('.manifest.json').write_text(json.dumps({'complete':True,'event_db_sha256':h.checksum(db),
                'source_bundle':{'manifest_sha256':h.checksum(sample)}}))
            batches=root/'batches.json'
            batches.write_text(json.dumps([{'cutoff':int(timestamp(day).timestamp()),'available_at':int(timestamp(day).timestamp())}
                                           for day in (10,26)]))
            hashes = {path:h.checksum(path) for path in (archive,sample,identity,db,batches)}
            report=h.run_handoff(archive,sample,identity,team_events=db,interest_batches=batches)
            self.assertTrue(report['serving_loader_accepts_input_version'])
            self.assertFalse(report['official_handoff_parity'])
            self.assertEqual(report['training_input']['team_reconstruction']['requests'],2)
            self.assertEqual(report['requests']['rank_train']['positives_for_fit'],1)
            self.assertEqual(report['requests']['validation']['positives_for_fit'],1)
            self.assertEqual(report['input_code_version'],lineage.input_code_receipt()['input_code_version'])
            self.assertEqual(hashes,{path:h.checksum(path) for path in hashes})
            fit.assert_not_called()

    def test_rebuilt_labels_are_independently_checked_before_fit(self):
        with TemporaryDirectory() as tmp, patch.object(ranking_training, 'fit_ranker') as fit:
            root = Path(tmp); inputs = fixture(root)
            with ZipFile(inputs[0]) as z: table = pq.read_table(pa.BufferReader(z.read(h.TABLE)))
            index = table.schema.get_field_index(h.LABEL)
            table = table.set_column(index, table.schema.field(index), pa.array([0]*len(table), type=table.schema.field(index).type))
            with patch.object(h, 'rebuild_table', return_value=(table, {})), self.assertRaisesRegex(ValueError, 'label differs'):
                h.run_handoff(*inputs, team_events=root/'unused', interest_batches=root/'unused')
            fit.assert_not_called()

    def test_training_rejects_any_candidate_order_feature_or_label_difference(self):
        with TemporaryDirectory() as tmp, patch.object(ranking_training, 'fit_ranker') as fit:
            root = Path(tmp)
            inputs = fixture(root)
            with ZipFile(inputs[0]) as archive:
                table = pq.read_table(pa.BufferReader(archive.read(h.TABLE)))
            output = root / 'unused'
            for field in ('requests', 'same_candidates', 'same_order', 'exact_inputs',
                          'changed_labels_or_candidates'):
                reconstruction = dict(requests=2, same_candidates=2, same_order=2, exact_inputs=2,
                                      changed_labels_or_candidates=0)
                reconstruction[field] = 1
                with self.subTest(field=field), patch.object(h, 'rebuild_table', return_value=(table, reconstruction)), \
                        patch.object(h, 'training_code_receipt', return_value={'git_commit':'a'*40}), \
                        self.assertRaisesRegex(ValueError, 'differ from the official handoff'):
                    h.run_handoff(*inputs, output, team_events=root/'events', interest_batches=root/'batches')
            fit.assert_not_called()
            self.assertFalse(output.exists())

    def test_saved_team_bundle_reloads_exact_scores_and_refuses_bad_lineage(self):
        # Only the synthetic fixture is fitted; official shared data is never trained by this suite.
        with TemporaryDirectory() as tmp:
            root = Path(tmp); inputs = fixture(root)
            with ZipFile(inputs[0]) as z: table = pq.read_table(pa.BufferReader(z.read(h.TABLE)))
            db, batches = root/'index.sqlite', root/'batches.json'
            db.write_bytes(b'fixture'); batches.write_bytes(b'[]')
            db.with_suffix('.manifest.json').write_text('{}')
            reconstruction = dict(requests=2, same_candidates=2, same_order=2, exact_inputs=2,
                                  changed_labels_or_candidates=0, event_db_sha256=h.checksum(db),
                                  interest_batches_sha256=h.checksum(batches))
            receipt = {'git_commit':'a'*40, 'files_sha256':{'fixture.py':'b'*64}, 'source_sha256':'c'*64}
            output = root/'추천 학습 검수'
            with patch.object(h, 'rebuild_table', return_value=(table, reconstruction)), \
                    patch.object(h, 'training_code_receipt', return_value=receipt):
                manifest = h.run_handoff(*inputs, output, team_events=db, interest_batches=batches)
            policy, booster, loaded = ranking_replay.load_team_ranker(output, 2_000_000_000)
            self.assertEqual(manifest, loaded)
            self.assertTrue(loaded['official_handoff_parity'])
            self.assertEqual(loaded['team_api'], 'unverified')
            self.assertIsNone(loaded['training_input']['exporter_input_code_version'])
            self.assertEqual(loaded['input_code_version'], lineage.input_code_receipt()['input_code_version'])
            samples = json.loads((output/'request-samples.json').read_bytes())
            self.assertEqual(samples['requests']['rank_train'], ['10-view'])
            self.assertEqual(manifest['train_cutoff_at'], timestamp(26).isoformat())
            self.assertEqual(manifest['label_cutoff_at'], timestamp(25).isoformat())
            self.assertNotEqual(manifest['label_cutoff_at'],
                                manifest['requests']['rank_train']['last_raw_session_event_for_rankable_groups_utc'])
            self.assertNotIn('train_cutoff_time_utc', manifest)
            self.assertNotIn('label_cutoff_time_utc', manifest)
            for key, value in [('input_route','offline'),('input_code_version','wrong'),('code_version','b'*40)]:
                invalid = {**manifest,key:value}
                with self.assertRaises(ValueError): lineage.validate_bundle_lineage(invalid)
            with self.assertRaisesRegex(ValueError, 'strictly before'):
                ranking_replay.load_team_ranker(output, 1572566400)
            with self.assertRaisesRegex(ValueError, 'sample differ'):
                ranking_replay.load_team_ranker(output, 2_000_000_000, expected_sample={'wrong':True})
            for value in (None, '2019-10-25T00:00:01Z'):
                invalid = {**manifest, 'label_cutoff_at': value}
                (output/'price-model.json').write_text(json.dumps(invalid), encoding='utf-8')
                with self.subTest(cutoff=value), self.assertRaisesRegex(ValueError, 'label_cutoff_at'):
                    lineage.load_team_ranker(output, 2_000_000_000)
            (output/'price-model.json').write_text(json.dumps(manifest), encoding='utf-8')
            (output/'ranker.txt').write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                ranking_replay.load_team_ranker(output, 2_000_000_000)

    def test_input_version_ignores_reporting_and_formatting_but_tracks_candidate_logic(self):
        module = importlib.import_module('ml.rec_model.inference')
        original = Path(module.__file__).read_text(encoding='utf-8')
        expected = lineage.input_code_receipt()
        with TemporaryDirectory() as tmp, patch.object(module, '__file__', str(Path(tmp)/'inference.py')):
            path = Path(module.__file__)
            self.assertEqual(original.count('이번 세션에서 관심을 보인 상품'), 1)
            self.assertEqual(original.count('event.action not in (0, 1)'), 1)
            variants = {
                'reporting': original.replace('이번 세션에서 관심을 보인 상품', 'another display reason'),
                'formatting': '\n\n' + original.replace('\n', '\r\n') + '\r\n',
                'comment': '# Candidate contract comment only.\n' + original,
            }
            for name, source in variants.items():
                with self.subTest(name):
                    path.write_bytes(source.encode())
                    self.assertEqual(lineage.input_code_receipt(), expected)
            path.write_text(original.replace('event.action not in (0, 1)', 'event.action not in (0,)'), encoding='utf-8')
            self.assertNotEqual(lineage.input_code_receipt(), expected)

    def test_cli_keeps_existing_flags_and_lists_handoff_mode(self):
        stream = StringIO()
        with patch('sys.argv',['ranking_training','--help']), redirect_stdout(stream):
            with self.assertRaises(SystemExit) as exited: ranking_training.main()
        self.assertEqual(exited.exception.code,0)
        for flag in ('--events','--sample','--sample-manifest','--output','--handoff-zip','--check-only'):
            self.assertIn(flag,stream.getvalue())

    def test_session_started_before_first_window(self):
        day = timestamp(8)
        times = [day + pd.Timedelta(minutes=m) for m in (-40, -15, 5, 6, 90)]
        events = pd.DataFrame({'event_id': list('abcde'), 'user_id': 9, 'product_id': 7,
                               'event_type': ['view', 'view', 'cart', 'purchase', 'view'],
                               'event_time': times, 'source': 'oct.csv', 'event_seq': range(5)})
        request = pd.DataFrame([{h.REQUEST: 'c', h.SESSION: 'a', h.TIME: times[2], 'user_id': '9',
                                 'request_source_file': 'oct.csv', 'request_source_row': 2, 'split': 'rank_train'}])
        with self.assertRaisesRegex(ValueError, 'began before'):
            h.check_labels(events, None, request, h.load_policy())

    def test_later_purchase_label_at_session_gap(self):
        start = timestamp(10)
        request = pd.DataFrame([{h.REQUEST: 'v', h.SESSION: 'v', h.TIME: start, 'user_id': '9',
                                 'request_source_file': 'oct.csv', 'request_source_row': 0, 'split': 'rank_train'}])
        for seconds, expected_label in ((1800, 1), (1801, 0)):
            with self.subTest(gap_seconds=seconds):
                events = pd.DataFrame({'event_id': ['v', 'p', 'coverage'], 'user_id': 9, 'product_id': 7,
                                       'event_type': ['view', 'purchase', 'view'], 'source': 'oct.csv',
                                       'event_seq': [0, 1, 2], 'event_time': [start, start + pd.Timedelta(seconds=seconds),
                                                                             start + pd.Timedelta(hours=2)]})
                candidate = pd.DataFrame([{h.REQUEST: 'v', h.SESSION: 'v', h.ITEM: '7', h.LABEL: expected_label}])
                h.check_labels(events, candidate, request, h.load_policy())

    def test_170_session_may_close_at_split_end_but_not_after_it(self):
        end = timestamp(25)
        start = end - pd.Timedelta(hours=1)
        candidate = pd.DataFrame([{h.REQUEST: 'v', h.SESSION: 'v', h.ITEM: '7', h.LABEL: 1}])
        request = pd.DataFrame([{h.REQUEST: 'v', h.SESSION: 'v', h.TIME: start, 'user_id': '9',
                                 'request_source_file': 'oct.csv', 'request_source_row': 0, 'split': 'rank_train'}])
        for seconds_before_end in (1801, 1800):
            with self.subTest(seconds_before_end=seconds_before_end):
                last = end - pd.Timedelta(seconds=seconds_before_end)
                events = pd.DataFrame({'event_id': ['v', 'p', 'coverage'], 'user_id': 9, 'product_id': 7,
                                       'event_type': ['view', 'purchase', 'view'], 'event_seq': [0, 1, 2],
                                       'source': 'oct.csv', 'event_time': [start, last, end + pd.Timedelta(hours=2)]})
                if seconds_before_end == 1801:
                    self.assertEqual(h.check_labels(events, candidate, request, h.load_policy())['v'], last)
                else:
                    with self.assertRaisesRegex(ValueError, 'not closed in its split'):
                        h.check_labels(events, candidate, request, h.load_policy())

    def test_incomplete_or_different_sample_rule(self):
        for key, value in (('complete', False), ('modulus', 100), ('seed', 42)):
            with self.subTest(key), TemporaryDirectory() as tmp:
                archive, sample, identity = fixture(Path(tmp))
                meta = json.loads(sample.read_bytes())
                meta[key] = value
                sample.write_text(json.dumps(meta), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'official 2%'):
                    h.run_handoff(archive, sample, identity)

class LabelCutoffTests(unittest.TestCase):
    def test_cutoff_requires_utc_matching_window_and_closed_labels(self):
        from copy import deepcopy
        base = {'windows': {'rank_train': ['2019-10-08', '2019-10-25'],
                            'validation': ['2019-10-25', '2019-11-01']},
                'label_cutoff_at': '2019-10-25T00:00:00Z',
                'policy': {'session_gap_seconds': 1800, 'session_gap_boundary': 'over'},
                'requests': {'rank_train': {'last_raw_session_event_for_rankable_groups_utc':
                                           '2019-10-24T23:29:59Z'}}}
        self.assertEqual(lineage.validate_label_cutoff(base).isoformat(), '2019-10-25T00:00:00+00:00')
        for value in (None, 1571961600, '', 'bad', '2019-10-25T00:00:00',
                      '2019-10-25T09:00:00+09:00', '2019-10-24T23:59:59Z', '2019-10-25T00:00:01Z'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                lineage.validate_label_cutoff({**base, 'label_cutoff_at': value})
        for change in ('missing', 'old_conflict', 'window', 'late_label', 'wrong_gap'):
            broken = deepcopy(base)
            if change == 'missing': del broken['label_cutoff_at']
            if change == 'old_conflict': broken['label_cutoff_time_utc'] = '2019-10-24T23:59:59Z'
            if change == 'window': broken['windows']['rank_train'][1] = '2019-10-26'
            if change == 'late_label': broken['requests']['rank_train']['last_raw_session_event_for_rankable_groups_utc'] = '2019-10-24T23:30:00Z'
            if change == 'wrong_gap': broken['policy']['session_gap_seconds'] = 1799
            with self.subTest(change=change), self.assertRaises(ValueError):
                lineage.validate_label_cutoff(broken)
