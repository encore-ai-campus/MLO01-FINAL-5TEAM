"""Contract fixtures only; no official learning, model registration or team services."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining import conversion_trial as trial
from ml.retraining.conversion_worker import ConversionWorker
from ml.retraining.official_inputs import prepare
from ml.retraining.parquet_quality import FORMAT, checker_metadata, days, gate_audit, shared_checker_root, source_identity
from ml.retraining.steps import run_inputs, validate_training_input
from ml.retraining.tests import test_official_purchase as fixtures


class ParquetPurchaseTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.OfficialPurchaseTrialTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.case, self.spec = fixture.case, fixture.spec
        self.root = self.case.root
        self.source_spec = deepcopy(fixture.source_spec)
        event_path = self.root/'fixture-Nov.parquet'
        from ml.retraining import official_inputs
        official_inputs.read_sources.return_value[0].to_parquet(event_path, index=False)
        frozen = self.spec['request']['frozen_input']
        release_path = Path(frozen['official_manifest']['path'])
        release = read_json(release_path)
        release['months'] = [{'file': event_path.name, 'sha256': digest(event_path),
                              'sample_rows': len(official_inputs.read_sources.return_value[0])}]
        write_json(release_path, release)
        frozen['official_manifest']['sha256'] = digest(release_path)
        sample = read_json(self.case.samples)
        sample['source_bundle']['manifest_sha256'] = digest(release_path)
        write_json(self.case.samples, sample)
        self.source_spec.update(official_release=frozen['official_manifest'],
            events={'path': str(event_path), 'sha256': digest(event_path)},
            sample_manifest={'path': str(self.case.samples), 'sha256': digest(self.case.samples)})
        source_path = self.root/'quality-source.json'
        write_json(source_path, self.source_spec)
        self.folder = self.root/'quality-prepared'
        prepare(self.source_spec, self.folder)
        self.spec['official_preparation'] = {'source_spec': {'path': str(source_path), 'sha256': digest(source_path)},
            'preparation': {'path': str(self.folder/'preparation.json'), 'sha256': digest(self.folder/'preparation.json')}}
        checker = shared_checker_root()
        required = (checker/'data09/required_event_checks.txt').read_text().split()
        limits = read_json(checker/'data09/local-limits.json')
        rows = [{'check_id': key, 'measurement': 0, 'failure_threshold': 'contract fixture', 'result': 'pass',
                 'severity': 'block'} for key in required]
        rows += [{'check_id': key, 'measurement': 0, 'failure_threshold': 'contract fixture', 'result': 'pass',
                  'severity': rule['severity']} for key, rule in limits.items()]
        period = [self.source_spec['training_period_utc'][0], self.source_spec['evaluation_period_utc'][1]]
        reports = []
        for index, scope in enumerate(['full_file', *days(period)]):
            path = self.root/f'quality-{index}.json'
            write_json(path, {'run_id': 'fixture-source-quality', 'scope': scope, 'source_sha256': digest(event_path),
                'rows': release['months'][0]['sample_rows'], 'downstream_allowed': True, 'check_rows': rows})
            reports.append({'scope': scope, 'artifact': {'path': str(path), 'sha256': digest(path)}})
        files = {event_path.name: digest(event_path)}
        self.receipt = {'format': FORMAT, 'run_id': 'fixture-source-quality', 'official_release': frozen['official_manifest'],
            'checker': checker_metadata(checker), 'snapshot_id': source_identity(files),
            'sources': [{'artifact': {'path': str(event_path), 'sha256': digest(event_path)},
                         'period_utc': period, 'reports': reports}],
            'evaluated_checks': len(rows)*len(reports), 'downstream_allowed': True}
        self.receipt_path = self.root/'fixture-quality-receipt.json'
        write_json(self.receipt_path, self.receipt)
        request = frozen['request']
        request.pop('delta_versions')
        request.update(input_format=FORMAT, snapshot_id=source_identity(files), source_files=files,
            quality_receipt={'path': str(self.receipt_path), 'sha256': digest(self.receipt_path)},
            training_period_utc=self.source_spec['training_period_utc'], validation_period_utc=self.source_spec['validation_period_utc'])
        frozen['quality_audit'] = gate_audit(request)
        self.refresh()

    def refresh(self):
        write_json(self.case.spec_path, self.spec)
        self.context = run_inputs(self.spec['request'], self.spec['quality_audit'], self.case.targets)
        self.worker = ConversionWorker(self.case.spec_path, self.folder, self.case.samples, self.root/'parquet-runs',
            spec_sha256=digest(self.case.spec_path))

    def test_worker_keeps_outer_delta_and_inner_file_identity_and_original_truth(self):
        with patch.object(trial, 'compare', side_effect=AssertionError('No scoring in preflight')):
            selected = self.worker.training_input(self.context)
        self.assertEqual(selected['delta_versions'], self.context['delta_versions'])
        self.assertNotIn('quality_receipt', selected)
        actual = selected['frozen_source']
        self.assertEqual(actual['input_format'], FORMAT)
        self.assertNotIn('delta_versions', actual)
        self.assertEqual(actual['replay_run_id'], 'provided-month')
        self.assertEqual(actual['quality_receipt'], self.context['frozen_input']['request']['quality_receipt'])
        validate_training_input(self.context, selected)
        result = read_json(self.worker.directory(self.context)[0]/'input-check.json')
        self.assertEqual(result['usable_rows'], {'training':6, 'validation':6, 'evaluation':6})
        self.assertFalse(result['trained'] or result['published'])
        self.case.fit.assert_not_called()
        self.case.tree.assert_not_called()

    def test_file_outer_gate_preserves_source_scope_without_invented_replay_id(self):
        source = self.spec['request']['frozen_input']['request']
        nested = self.spec['request']['frozen_input']
        self.spec['request'] = {**deepcopy(source), 'run_id':'fixture-file-outer', 'frozen_input':nested}
        self.spec['request'].pop('replay_run_id')
        self.spec['quality_audit'] = gate_audit(self.spec['request'])
        self.refresh()
        selected = self.worker.training_input(self.context)
        self.assertNotIn('replay_run_id', selected)
        self.assertNotIn('delta_versions', selected)
        self.assertEqual(selected['source_files'], source['source_files'])
        self.assertEqual(selected['frozen_source']['replay_run_id'], 'provided-month')

    def test_parquet_contract_cannot_be_used_to_relax_API_prediction_truth(self):
        spec = deepcopy(self.spec)
        spec.pop('official_preparation')
        with patch('ml.retraining.conversion_trial.TeamSnapshot.load') as loader:
            with self.assertRaisesRegex(ValueError, 'not API prediction truth'):
                trial.prepare(spec, self.folder, self.case.samples, self.case.targets,
                              team_labels=self.case.labels, confirmations=self.case.confirmations)
            loader.assert_not_called()

    def test_missing_or_changed_quality_blocks_before_prepared_row_loader(self):
        for change in ({'quality_receipt': {'path':str(self.receipt_path), 'sha256':'f'*64}},
                       {'source_files': {'another': 'f'*64}}, {'delta_versions': {'silver_behavior':0}}):
            spec = deepcopy(self.spec)
            spec['request']['frozen_input']['request'].update(change)
            with self.subTest(change=change), patch('ml.retraining.official_purchase.native_purchase_rows') as rows:
                with self.assertRaises(ValueError):
                    trial.prepare(spec, self.folder, self.case.samples, self.case.targets)
                rows.assert_not_called()
        self.case.fit.assert_not_called()

    def test_quality_report_mutation_is_rechecked_at_stage_boundary(self):
        _, prepared, _, _ = self.worker.prepared(self.context)
        path = Path(self.receipt['sources'][0]['reports'][0]['artifact']['path'])
        path.write_bytes(path.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            trial.verify_inputs(prepared)
        self.case.fit.assert_not_called()

    def test_source_metadata_rejects_another_official_release_or_period(self):
        for key, value in (('official_release', {'path':self.source_spec['official_release']['path'], 'sha256':'f'*64}),
                           ('events', {'path':self.source_spec['events']['path'], 'sha256':'f'*64})):
            spec = deepcopy(self.spec)
            source = {**self.source_spec, key:value}
            path = self.root/('wrong-'+key+'.json')
            write_json(path, source)
            spec['official_preparation']['source_spec']={'path':str(path),'sha256':digest(path)}
            with self.subTest(key=key), patch('ml.retraining.official_purchase.native_purchase_rows') as rows:
                with self.assertRaises(ValueError):
                    trial.prepare(spec,self.folder,self.case.samples,self.case.targets)
                rows.assert_not_called()

    def test_registration_receipt_uses_real_file_hashes_without_fake_delta_versions(self):
        selected = self.worker.training_input(self.context)
        # The existing fixture writes saved zero weights; it never fits a model.
        candidate = self.worker.train(self.context,selected,None)
        report = self.case.eligible(candidate)
        period = self.context['evaluation_period_utc']
        report.update(run_id=self.context['run_id'],period_utc=period)
        report['decision']['evaluation_period_utc']=period
        with patch.object(self.worker,'compare',return_value=report):
            _, receipt = self.worker.registration_inputs(self.context,candidate)
        source = self.context['frozen_input']['request']
        self.assertEqual(receipt['input_tables'],source['source_files'])
        self.assertEqual(receipt['dataset_version'],source['snapshot_id'])
        self.assertEqual(receipt['quality_receipt'],source['quality_receipt'])
        self.assertNotEqual(receipt['input_tables'],self.context['delta_versions'])


if __name__=='__main__':
    unittest.main()
