"""Official provenance gate tests; no models are trained or externally registered."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ml import official_sample as official, trial_registry as registry, verify_trial_worker as worker
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, SCHEMAS


class OfficialRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = {'git_commit': 'a' * 40, 'files_sha256': {'ml/train.py': 'b' * 64}}
        self.source['source_sha256'] = sha256(json.dumps(
            self.source['files_sha256'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def evidence(self, name='conversion_model'):
        directory = 'conversion' if name == 'conversion_model' else 'recommendation'
        folder = self.root / directory
        folder.mkdir(exist_ok=True)
        origin = {'sample_manifest_sha256': official.MANIFEST_SHA256,
                  'sample_identity_manifest_sha256': official.IDENTITY_SHA256}
        october = {'sha256': official.OCTOBER_SHA256, 'sample_rows': 848343, 'sample_users': 60130}
        report = {'training_executed': True, 'training_code': deepcopy(self.source)}
        if name == 'conversion_model':
            report.update(origin, sample={**official.SAMPLE, 'official_user_list_sha256': official.USERS_SHA256,
                                         'official_user_count': 157092, 'october_source': october})
        else:
            features, price_policy = registry.recommendation_contract()
            report.update(code_version=self.source['git_commit'], features=features,
                          price_policy=price_policy, feature_dtype='float32', input_code_version='f' * 64,
                          training_input={**origin, 'team_sample': dict(official.SAMPLE),
                                          'sample_users_sha256': official.USERS_SHA256,
                                          'sample_users_all_months': 157092, 'october': october})
        prefix = 'conversion' if name == 'conversion_model' else 'rec'
        receipt = {'sample_version': official.SAMPLE['version'], 'dataset_version': official.SAMPLE['version'],
                   'code_version': self.source['git_commit'], 'deploy_version': f'{prefix}-2026.12.02-1',
                   'feature_version': 'sequence-input-v1', 'train_cutoff_at': '2019-10-31T23:59:59Z',
                   'input_tables': {'events': 0}, 'metrics': {'probe': 1.0}}
        if name == 'rec_model':
            receipt['feature_version'] = report['input_code_version']
        self.write_report(folder, name, report)
        (folder / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
        return folder, report, receipt

    def write_report(self, folder, name, report):
        filename = 'report.json' if name == 'conversion_model' else 'price-model.json'
        (folder / filename).write_text(json.dumps(report), encoding='utf-8')

    def test_provenance_gate_never_imports_unsubmitted_training_modules(self):
        import builtins
        original = builtins.__import__
        blocked = {'ml.rec_model.lineage', 'ml.rec_model.handoff_training',
                   'ml.rec_model.contracts', 'ml.rec_model.price_inputs'}

        def without_training(name, *args, **kwargs):
            if name in blocked:
                raise AssertionError('Registration imported unsubmitted training code: ' + name)
            return original(name, *args, **kwargs)

        for name in ('conversion_model', 'rec_model'):
            folder, _, receipt = self.evidence(name)
            with patch('builtins.__import__', side_effect=without_training):
                self.assertEqual(official.validate_official_training(name, folder, receipt), official.SAMPLE)

    def test_official_evidence_accepts_both_models(self):
        for name in ('conversion_model', 'rec_model'):
            folder, _, receipt = self.evidence(name)
            self.assertEqual(official.validate_official_training(name, folder, receipt), official.SAMPLE)

    def test_changing_only_sample_name_does_not_admit_a_different_roster(self):
        for name in ('conversion_model', 'rec_model'):
            folder, report, receipt = self.evidence(name)
            sample = report['sample'] if name == 'conversion_model' else report['training_input']['team_sample']
            sample['user_list_sha256'] = '0' * 64
            self.write_report(folder, name, report)
            with self.assertRaisesRegex(ValueError, 'membership'):
                official.validate_official_training(name, folder, receipt)

    def test_manifest_identity_and_october_hashes_cannot_be_substituted(self):
        for name in ('conversion_model', 'rec_model'):
            folder, good, receipt = self.evidence(name)
            for field in ('sample_manifest_sha256', 'sample_identity_manifest_sha256', 'october'):
                report = deepcopy(good)
                origin = report if name == 'conversion_model' else report['training_input']
                if field == 'october':
                    october = report['sample']['october_source'] if name == 'conversion_model' else origin['october']
                    october['sha256'] = '0' * 64
                else:
                    origin[field] = '0' * 64
                self.write_report(folder, name, report)
                with self.subTest(model=name, field=field), self.assertRaises(ValueError):
                    official.validate_official_training(name, folder, receipt)

    def test_missing_evidence_and_incomplete_training_are_rejected(self):
        folder, good, receipt = self.evidence()
        for field in ('training_code', 'sample', 'sample_manifest_sha256', 'training_executed'):
            report = deepcopy(good)
            del report[field]
            self.write_report(folder, 'conversion_model', report)
            with self.subTest(field=field), self.assertRaises(ValueError):
                official.validate_official_training('conversion_model', folder, receipt)

    def test_receipt_dataset_sample_and_commit_must_match(self):
        folder, _, receipt = self.evidence()
        for key in ('sample_version', 'dataset_version', 'code_version'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                official.validate_official_training('conversion_model', folder, {**receipt, key: 'fixture-only'})

    def test_source_manifest_and_commit_are_required(self):
        folder, good, receipt = self.evidence()
        for key, value in (('git_commit', None), ('files_sha256', {}), ('source_sha256', '0' * 64)):
            report = deepcopy(good)
            report['training_code'][key] = value
            self.write_report(folder, 'conversion_model', report)
            with self.subTest(key=key), self.assertRaises(ValueError):
                official.validate_official_training('conversion_model', folder, receipt)

    def test_recommendation_input_version_must_be_valid_and_match_receipt(self):
        folder, report, receipt = self.evidence('rec_model')
        for value in ('old-offline-route', 'e' * 64):
            report['input_code_version'] = value
            self.write_report(folder, 'rec_model', report)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'input version'):
                official.validate_official_training('rec_model', folder, receipt)

    def test_shared_registration_accepts_model_swap_and_weekly_report_formats(self):
        for name in ('conversion_model', 'rec_model'):
            folder, report, receipt = self.evidence(name)
            del report['training_executed']
            del report['training_code']
            receipt.update(dataset_version='weekly-or-smoke', sample_version='weekly-or-smoke')
            relation = None
            if name == 'conversion_model':
                scaled, columns = SCHEMAS[MODEL_FORMAT]
                raw = registry.encode(dict(version=MODEL_FORMAT, scaled_columns=scaled, columns=columns,
                                           mean=[0] * len(scaled), scale=[1] * len(scaled),
                                           coefficients=[0] * len(columns), intercept=-2))
                (folder / 'logistic.json').write_bytes(raw)
                report.update(input_version=receipt['feature_version'], sample={'version': receipt['sample_version']},
                              files_sha256={'logistic.json': registry.digest(raw)})
            else:
                raw, policy = b'ranker fixture', b'{}'
                (folder / 'ranker.txt').write_bytes(raw)
                (folder / 'policy.json').write_bytes(policy)
                report['training_input'] = {'team_sample': {'version': receipt['sample_version']}}
                report['checksums'] = {'ranker.txt': registry.digest(raw), 'policy.json': registry.digest(policy)}
                relation = {'retriever_version': 'test', 'train_cutoff_at': receipt['train_cutoff_at'],
                            'data_cutoff_at': '2019-11-01T00:00:00Z'}
            receipt['model_sha256'] = registry.digest(raw)
            self.write_report(folder, name, report)
            uri = 'http://unused.invalid'
            s3, client = Mock(), Mock(tracking_uri=uri)
            client.create_registered_model.side_effect = RuntimeError('registry reached')
            mlflow = Mock(get_registry_uri=Mock(return_value=uri), get_tracking_uri=Mock(return_value=uri))
            with self.subTest(name=name), patch.dict('sys.modules', {
                'mlflow': mlflow, 'mlflow.exceptions': Mock(MlflowException=type('FakeMlflowError', (Exception,), {})),
            }), patch.object(registry, 'read_ranker'), self.assertRaisesRegex(RuntimeError, 'registry reached'):
                registry.register_trial(s3, 'bucket', 'trial', client, 'experiment', name, folder, receipt,
                                        relation=relation, relation_status=lambda value: True, shared=True)
            client.create_registered_model.assert_called_once()
            self.assertFalse(s3.mock_calls)

    def cli_args(self, folder):
        return ['registry', '--model-name', 'rec_conversion', '--training-folder', str(folder),
                '--receipt', str(folder/'receipt.json'), '--trial-id', 'test', '--bucket', 'unused']

    def test_cli_rejects_fixture_before_registration(self):
        folder, report, receipt = self.evidence()
        report['sample']['version'] = 'synthetic'
        self.write_report(folder, 'conversion_model', report)
        argv = self.cli_args(folder)
        for option in ('--shared-tracking-uri', '--trial-tracking-uri'):
            with patch('sys.argv', argv + [option, 'http://unused.invalid']), \
                    patch.object(registry, 'register_trial') as publish, \
                    self.assertRaisesRegex(ValueError, 'Official 2%'):
                registry.main()
            publish.assert_not_called()

    def test_cli_rejects_dataset_version_conflict_before_creating_experiment(self):
        folder, _, receipt = self.evidence()
        receipt['train_data_version'] = 'conflicting-version'
        (folder / 'receipt.json').write_bytes(registry.encode(receipt))
        mlflow = Mock()
        with patch('sys.argv', self.cli_args(folder) + ['--trial-tracking-uri', 'http://unused.invalid']), \
                patch.dict('sys.modules', {'mlflow': mlflow}), \
                self.assertRaisesRegex(ValueError, 'Conflicting dataset versions'):
            registry.main()
        self.assertFalse(mlflow.mock_calls)

    def test_cli_passes_same_report_bytes_to_validation_and_publication(self):
        folder, _, _ = self.evidence()
        original = (folder / 'report.json').read_bytes()
        mlflow = Mock()

        def validate(*args, **kwargs):
            official.validate_official_training(*args, **kwargs)
            (folder / 'report.json').write_bytes(b'{}')

        with patch('sys.argv', self.cli_args(folder) + ['--trial-tracking-uri', 'http://unused.invalid']), \
                patch.dict('sys.modules', {'mlflow': mlflow, 'mlflow.exceptions': Mock(), 'boto3': Mock()}), \
                patch.object(registry, 'read_training_report', wraps=official.read_training_report) as read, \
                patch.object(registry, 'validate_official_training', side_effect=validate) as check, \
                patch.object(registry, 'training_files') as prepare, \
                patch.object(registry, 'register_trial', return_value={}) as publish, patch('builtins.print'):
            registry.main()
        read.assert_called_once_with('conversion_model', folder)
        self.assertEqual([call.call_args.kwargs['report_bytes'] for call in (check, prepare, publish)],
                         [original] * 3)

    def test_recommendation_bundle_keeps_the_checked_report_bytes(self):
        folder, report, receipt = self.evidence('rec_model')
        raw, policy = b'ranker fixture', b'{}'
        (folder / 'ranker.txt').write_bytes(raw)
        (folder / 'policy.json').write_bytes(policy)
        report['checksums'] = {'ranker.txt': registry.digest(raw), 'policy.json': registry.digest(policy)}
        receipt['model_sha256'] = registry.digest(raw)
        original = registry.encode(report)
        official.validate_official_training('rec_model', folder, receipt, report_bytes=original)
        (folder / 'price-model.json').write_bytes(b'{}')
        with patch.object(registry, 'read_ranker'):
            files, _ = registry.training_files('rec_model', folder, receipt, {'retriever_version': 'test'},
                                              report_bytes=original)
        self.assertEqual(files['price-model.json'], original)

    def test_worker_rejects_fixture_before_client_imports(self):
        folder, report, _ = self.evidence()
        report['sample']['version'] = 'synthetic'
        self.write_report(folder, 'conversion_model', report)
        with patch.object(worker, 'import_module') as clients, self.assertRaisesRegex(ValueError, 'Official 2%'):
            worker.check_worker(self.root)
        clients.assert_not_called()
