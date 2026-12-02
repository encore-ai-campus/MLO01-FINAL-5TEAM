"""Official provenance gate tests; no models are trained or externally registered."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ml import official_sample as official, trial_registry as registry, verify_trial_worker as worker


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
        receipt = {'sample_version': official.SAMPLE['version'], 'dataset_version': official.SAMPLE['version'],
                   'code_version': self.source['git_commit']}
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
        for key in receipt:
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

    def test_direct_registration_rejects_fixture_before_external_calls(self):
        for shared in (False, True):
            folder, _, _ = self.evidence()
            (folder / 'report.json').write_text('{"training_executed":true,"sample":{"version":"synthetic"}}')
            s3, client = Mock(), Mock()
            receipt = dict(deploy_version='conversion-2026.12.02-1', feature_version='sequence-input-v1',
                           dataset_version=official.SAMPLE['version'], sample_version=official.SAMPLE['version'],
                           train_cutoff_at='2019-10-20T23:29:16Z', code_version='a'*40,
                           input_tables={'training.parquet': 'b'*64}, metrics={'ap': .2})
            with self.subTest(shared=shared), self.assertRaisesRegex(ValueError, 'Official 2%'):
                registry.register_trial(s3, 'bucket', 'trial', client, 'experiment', 'conversion_model',
                                        folder, receipt, shared=shared)
            self.assertFalse(s3.mock_calls or client.mock_calls)

    def test_cli_rejects_fixture_before_registration(self):
        folder, report, receipt = self.evidence()
        report['sample']['version'] = 'synthetic'
        self.write_report(folder, 'conversion_model', report)
        argv = ['registry', '--model-name', 'rec_conversion', '--training-folder', str(folder),
                '--receipt', str(folder/'receipt.json'), '--trial-id', 'test', '--bucket', 'unused']
        for option in ('--shared-tracking-uri', '--trial-tracking-uri'):
            with patch('sys.argv', argv + [option, 'http://unused.invalid']), \
                    patch.object(registry, 'register_trial') as publish, \
                    self.assertRaisesRegex(ValueError, 'Official 2%'):
                registry.main()
            publish.assert_not_called()

    def test_worker_rejects_fixture_before_client_imports(self):
        folder, report, _ = self.evidence()
        report['sample']['version'] = 'synthetic'
        self.write_report(folder, 'conversion_model', report)
        with patch.object(worker, 'import_module') as clients, self.assertRaisesRegex(ValueError, 'Official 2%'):
            worker.check_worker(self.root)
        clients.assert_not_called()
