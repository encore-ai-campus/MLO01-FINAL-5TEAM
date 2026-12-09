"""Synthetic contract fixtures only; no official training, services, audit publication or model registration."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from ml.conversion_model.data_prep.team_data import load_samples
from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining import conversion_trial as trial
from ml.retraining.conversion_worker import ConversionWorker
from ml.retraining.official_inputs import prepare
from ml.retraining.steps import run_inputs
from ml.retraining.tests import test_frozen_input as frozen_fixtures
from ml.retraining.tests import test_official_inputs as input_fixtures


class OfficialPurchaseTrialTest(unittest.TestCase):
    def setUp(self):
        self.base = frozen_fixtures.FrozenInputTest()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.case, self.spec = self.base.case, self.base.spec
        data = input_fixtures.OfficialInputsTests()
        data.setUp()
        # Preserve each fixture's supplied IDs; only use the existing test roster.
        users = {str(day * 10 + bought): 'synthetic-b' if bought else 'synthetic-a'
                 for day in (1, 21, 27) for bought in (False, True)}
        data.events['user_id'] = data.events.user_id.map(users)
        data.sessions['user_id'] = data.sessions.user_id.map(users)
        identity = load_samples(self.case.samples)[200].identity()
        self.enterContext(patch('ml.retraining.official_inputs.read_sources',
                               return_value=(data.events, data.sessions, identity, {})))
        self.source_spec = {**data.spec, 'sample_manifest': {'path': str(self.case.samples), 'sha256': digest(self.case.samples)}}
        self.folder = self.case.root / 'official-prepared'
        prepare(self.source_spec, self.folder)
        source = self.case.root / 'source-spec.json'
        write_json(source, self.source_spec)
        self.spec['official_preparation'] = {'source_spec': {'path': str(source), 'sha256': digest(source)},
            'preparation': {'path': str(self.folder / 'preparation.json'), 'sha256': digest(self.folder / 'preparation.json')}}
        self.spec['training'].update(training_period_utc=data.spec['training_period_utc'],
                                     validation_period_utc=data.spec['validation_period_utc'])
        self.spec['evaluation_period_utc'] = data.spec['evaluation_period_utc']
        for request in (self.spec['request'], self.spec['request']['frozen_input']['request']):
            request.update(cutoff_utc=data.spec['validation_period_utc'][1],
                           evaluation_period_utc=data.spec['evaluation_period_utc'])
        self.spec['request']['frozen_input']['request']['replay_run_id'] = 'provided-month'
        self.refresh()

    def refresh(self):
        write_json(self.case.spec_path, self.spec)
        self.context = run_inputs(self.spec['request'], self.spec['quality_audit'], self.case.targets)
        self.worker = ConversionWorker(self.case.spec_path, self.folder, self.case.samples, self.case.root / 'official-runs',
                                       spec_sha256=digest(self.case.spec_path))

    def test_common_worker_preflight_accepts_explicit_offline_rows_without_api_truth_fabrication(self):
        with patch.object(trial, 'compare', side_effect=AssertionError('No scoring during preflight')):
            selected = self.worker.training_input(self.context)
        self.case.fit.assert_not_called()
        self.assertIsNone(selected['labels_sha256'])
        self.assertEqual(selected['frozen_source']['row_origin'], 'official_event_anchor_with_supplied_session_truth')
        self.assertEqual(selected['frozen_source']['replay_run_id'], 'provided-month')
        self.assertEqual(selected['replay_run_id'], 'rehearsal-replay')
        self.assertEqual(selected['snapshot_id'], 'rehearsal-snapshot')
        self.assertEqual(selected['frozen_source']['snapshot_id'], 'fixture')
        root = self.worker.directory(self.context)[0]
        self.assertEqual(read_json(root / 'input-check.json')['usable_rows'],
                         {'training': 6, 'validation': 6, 'evaluation': 6})
        self.assertFalse((root / 'candidate').exists())

    def test_existing_trial_train_compare_contract_uses_same_rows_and_order(self):
        # The saved synthetic fixture substitutes fitting; this is not official model training.
        selected = self.worker.training_input(self.context)
        candidate = self.worker.train(self.context, selected, None)
        report = self.worker.compare(self.context, candidate)
        self.assertEqual(report['counts']['common_rows'], 6)
        self.assertEqual(report['evaluation']['all']['purchase_visits'], 1)
        self.assertEqual(report['evaluation']['all']['nonpurchase_visits'], 1)
        self.assertEqual(self.worker.decision(self.context, candidate, report), 'defer')

    def test_missing_or_mismatched_source_audit_never_reaches_official_loader(self):
        for change in ({'status': 'fail'}, {'snapshot_id': 'wrong'}, {'delta_versions': {'silver_behavior': 999}}):
            spec = deepcopy(self.spec)
            spec['request']['frozen_input']['quality_audit'].update(change)
            with patch('ml.retraining.official_purchase.prepare_official_trial') as loader:
                with self.assertRaises(ValueError):
                    trial.prepare(spec, self.folder, self.case.samples, self.case.targets)
                loader.assert_not_called()
        self.case.fit.assert_not_called()

    def test_plain_replay_or_mixed_prediction_truth_files_are_not_allowed(self):
        for labels, confirmations in ((self.case.labels, None), (None, self.case.confirmations)):
            with self.assertRaisesRegex(ValueError, 'Do not mix'):
                trial.prepare(self.spec, self.folder, self.case.samples, self.case.targets,
                              team_labels=labels, confirmations=confirmations)
        plain = deepcopy(self.spec)
        plain['request'].pop('frozen_input')
        with self.assertRaisesRegex(ValueError, 'separately audited'):
            trial.prepare(plain, self.folder, self.case.samples, self.case.targets)

    def test_source_scope_window_or_file_change_is_rejected_before_fit(self):
        for mode in ('scope', 'period', 'path', 'changed'):
            with self.subTest(mode=mode):
                spec = deepcopy(self.spec)
                folder = self.folder
                if mode == 'scope':
                    spec['request']['frozen_input']['request']['replay_run_id'] = 'different-month'
                elif mode == 'period':
                    spec['training']['validation_period_utc'][1] = '2019-11-26T00:00:00Z'
                elif mode == 'path':
                    folder = folder.parent
                else:
                    path = self.folder / 'evaluation.parquet'
                    before = path.read_bytes()
                    path.write_bytes(before + b'changed')
                try:
                    with self.assertRaises(ValueError):
                        trial.prepare(spec, folder, self.case.samples, self.case.targets)
                finally:
                    if mode == 'changed':
                        path.write_bytes(before)
        self.case.fit.assert_not_called()

    def test_boundary_recheck_detects_changed_prepared_features(self):
        _, prepared, _, _ = self.worker.prepared(self.context)
        path = self.folder / 'training.parquet'
        path.write_bytes(path.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, 'changed during'):
            trial.verify_inputs(prepared)


if __name__ == '__main__':
    unittest.main()
