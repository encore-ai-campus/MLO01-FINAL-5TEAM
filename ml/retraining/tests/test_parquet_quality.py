"""File quality gates reject incomplete or mismatched receipts before either model fits."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ml.retraining.parquet_quality import (FORMAT, checker_metadata, checksum, gate_audit,
    json_write, source_identity, verify_receipt, shared_checker_root)
from ml.retraining.steps import load_targets, run_inputs, validate_training_input


class ParquetQualityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.checker = shared_checker_root()
        source = self.root/'official.parquet'
        source.write_bytes(b'unit-fixture-only-not-an-official-training-file')
        roster = self.root/'users.parquet'
        roster.write_bytes(b'fixture-roster')
        release = self.root/'manifest.json'
        json_write(release, {'complete': True, 'modulus': 50,
            'user_file': {'file': roster.name, 'sha256': checksum(roster)},
            'months': [{'file': source.name, 'sha256': checksum(source), 'sample_rows': 2}]})
        self.files = {source.name: checksum(source)}
        required = (self.checker/'data09/required_event_checks.txt').read_text().split()
        limits = json.loads((self.checker/'data09/local-limits.json').read_bytes())
        rows = [{'check_id': key, 'measurement': 0, 'failure_threshold': 'shared',
                 'result': 'pass', 'severity': 'block'} for key in required]
        rows += [{'check_id': key, 'measurement': 0, 'failure_threshold': 'shared',
                  'result': 'pass', 'severity': rule['severity']} for key, rule in limits.items()]
        self.reports = []
        for index, scope in enumerate(['full_file', '2019-11-01', '2019-11-02', '2019-11-03']):
            path = self.root/f'report-{index}.json'
            json_write(path, {'run_id': 'checked-source', 'scope': scope, 'rows': 2,
                'source_sha256': checksum(source), 'downstream_allowed': True, 'check_rows': rows})
            self.reports.append({'scope': scope, 'artifact': {'path': str(path), 'sha256': checksum(path)}})
        self.receipt_path = self.root/'receipt.json'
        self.receipt = {'format': FORMAT, 'run_id': 'checked-source', 'checker': checker_metadata(self.checker),
            'official_release': {'path': str(release), 'sha256': checksum(release)},
            'snapshot_id': source_identity(self.files), 'downstream_allowed': True,
            'evaluated_checks': len(rows)*4, 'sources': [{'artifact': {'path': str(source), 'sha256': checksum(source)},
                'period_utc': ['2019-11-01T00:00:00Z', '2019-11-04T00:00:00Z'], 'reports': self.reports}]}
        self.request = {'run_id': 'demo-orchestration', 'model': 'conversion_model', 'mode': 'demo',
            'input_format': FORMAT, 'snapshot_id': source_identity(self.files), 'source_files': self.files,
            'sample_version': 'fixture', 'current_version': 'fixture-current', 'code_version': 'a'*40,
            'cutoff_utc': '2019-11-03T00:00:00Z',
            'training_period_utc': ['2019-11-01T00:00:00Z', '2019-11-02T00:00:00Z'],
            'validation_period_utc': ['2019-11-02T00:00:00Z', '2019-11-03T00:00:00Z'],
            'evaluation_period_utc': ['2019-11-03T00:00:00Z', '2019-11-04T00:00:00Z']}
        self.save()

    def save(self):
        json_write(self.receipt_path, self.receipt)
        self.request['quality_receipt'] = {'path': str(self.receipt_path), 'sha256': checksum(self.receipt_path)}

    def change_report(self, index, fn):
        path = Path(self.reports[index]['artifact']['path'])
        report = json.loads(path.read_bytes())
        fn(report)
        json_write(path, report)
        self.reports[index]['artifact']['sha256'] = checksum(path)
        self.save()

    def test_both_model_gates_verify_actual_receipt_without_delta(self):
        for model in ('conversion_model', 'rec_model'):
            request = {**self.request, 'model': model}
            if model == 'rec_model':
                request.update(evaluation_mode='fixed_official', fixed_input_sha256='c'*64)
            audit = gate_audit(request)
            context = run_inputs(request, audit, load_targets())
            evidence = {'snapshot_id': context['snapshot_id'], 'source_files': self.files,
                'quality_receipt': context['quality_receipt'], 'sample_bps': 200, 'sample_version': 'fixture',
                'last_training_event_utc': '2019-11-01T12:00:00Z',
                'last_label_confirmed_at_utc': '2019-11-02T12:00:00Z', 'relation_data_version': 'c'*64}
            self.assertEqual(validate_training_input(context, evidence), evidence)
            with self.assertRaises(ValueError):
                validate_training_input(context, {**evidence, 'source_files': {'other': 'd'*64}})

    def test_runtime_error_missing_duplicate_and_failed_check_block(self):
        original = deepcopy(self.receipt)
        for outcome in ('execution_error', 'missing_check', 'violation', 'warning'):
            with self.subTest(outcome=outcome):
                self.change_report(0, lambda r: r['check_rows'][0].update(result=outcome))
                with self.assertRaises(ValueError):
                    gate_audit(self.request)
        self.change_report(0, lambda r: r['check_rows'][0].update(result='pass'))
        self.change_report(0, lambda r: r['check_rows'].pop())
        with self.assertRaises(ValueError):
            gate_audit(self.request)
        self.receipt = original

    def test_source_and_report_byte_mutation_block_without_retrusting_hash(self):
        Path(self.reports[0]['artifact']['path']).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            gate_audit(self.request)

    def test_required_source_bytes_are_rehashed(self):
        path = Path(self.receipt['sources'][0]['artifact']['path'])
        path.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            gate_audit(self.request)

    def test_coverage_count_checker_and_identity_changes_block(self):
        for mutate in (lambda r: r['sources'][0]['reports'].pop(),
                       lambda r: r.update(evaluated_checks=1),
                       lambda r: r.update(snapshot_id='invented'),
                       lambda r: r['checker'].update({'data09/daily_quality_batch.py':'f'*64}),
                       lambda r: r.update(downstream_allowed=False)):
            original = deepcopy(self.receipt)
            mutate(self.receipt)
            self.save()
            with self.assertRaises(ValueError):
                gate_audit(self.request)
            self.receipt = original
        self.save()

    def test_warning_is_allowed_only_for_actual_shared_distribution_rule(self):
        def warning(report):
            row = next(r for r in report['check_rows'] if r['check_id'] == 'brand_null_rate')
            row.update(measurement=.5, result='warning')
        self.change_report(0, warning)
        gate_audit(self.request)
        self.change_report(0, lambda r: next(x for x in r['check_rows'] if x['check_id']=='brand_null_rate').update(result='pass'))
        with self.assertRaises(ValueError):
            gate_audit(self.request)

    def test_normal_operation_fake_delta_and_unchecked_period_are_rejected(self):
        for change in ({'mode': 'normal'}, {'input_format': 'unknown'}, {'delta_versions': {'silver':0}},
                       {'validation_period_utc': ['2019-11-01T00:00:00Z','2019-11-03T00:00:00Z']},
                       {'evaluation_period_utc': ['2019-11-03T00:00:00Z','2019-11-05T00:00:00Z']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                gate_audit({**self.request, **change})

    def test_supplied_success_summary_cannot_override_actual_failed_receipt(self):
        audit = gate_audit(self.request)
        audit['passed_checks'] -= 1
        with self.assertRaises(ValueError):
            run_inputs(self.request, audit, load_targets())

    def test_purchase_preparation_is_not_read_when_quality_or_source_binding_fails(self):
        from unittest.mock import patch
        from ml.retraining.official_inputs import check_purchase
        audit = gate_audit(self.request)
        audit['downstream_allowed'] = False
        with patch('ml.retraining.official_inputs.native_purchase_rows') as rows:
            with self.assertRaises(ValueError):
                check_purchase({}, {}, quality={'request': self.request, 'audit': audit})
            rows.assert_not_called()
        source = self.receipt['sources'][0]['artifact']
        spec = {'official_release': self.receipt['official_release'],
                'events': {**source, 'sha256': 'f'*64}}
        with patch('ml.retraining.official_inputs.native_purchase_rows') as rows:
            with self.assertRaisesRegex(ValueError, 'checked official sources'):
                check_purchase(spec, {}, quality={'request': self.request, 'audit': gate_audit(self.request)})
            rows.assert_not_called()


if __name__ == '__main__':
    unittest.main()
