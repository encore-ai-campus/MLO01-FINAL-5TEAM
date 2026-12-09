"""Boundary guards work without Spark, Delta, boto3 or a live service."""
import copy
import importlib.util
import subprocess
import sys
import json
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'data09' / 'publication_batch' / 'batch_runner.py'
spec = importlib.util.spec_from_file_location('publication_batch_runner', SCRIPT)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)
launcher_spec = importlib.util.spec_from_file_location('publication_launcher', SCRIPT.with_name('start_publication.py'))
launcher = importlib.util.module_from_spec(launcher_spec)
launcher_spec.loader.exec_module(launcher)


class PublicationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.receipt = {
            'run_id': 'rehearsal-20261210', 'boundary_time_utc': '2019-11-02T00:00:00Z',
            'delta_version': 7, 'delta_uri': 's3a://test/silver', 'action_topic': 'actions',
            'end_offsets': {'0': 4, '1': 8},
            'completed_offsets': {name: {'0': 4, '1': 8} for name in ('decision', 'redis', 'delta')},
        }

    def validate(self, receipt):
        return batch.validate_receipt(receipt, 'rehearsal-20261210', '2019-11-02T00:00:00Z', 7)

    def test_complete_partition_positions_pass(self):
        self.assertIs(self.validate(self.receipt), self.receipt)

    def test_wrong_run_cutoff_or_version_fails(self):
        for field, value in [('run_id', 'other'), ('boundary_time_utc', '2019-11-03T00:00:00Z'), ('delta_version', 8)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, **{field: value}))

    def test_unprocessed_partition_in_any_consumer_fails(self):
        for consumer in ('decision', 'redis', 'delta'):
            receipt = copy.deepcopy(self.receipt)
            receipt['completed_offsets'][consumer]['1'] = 7
            with self.subTest(consumer=consumer), self.assertRaises(ValueError):
                self.validate(receipt)

    def test_missing_partition_fails(self):
        receipt = copy.deepcopy(self.receipt)
        del receipt['completed_offsets']['redis']['0']
        with self.assertRaises(ValueError):
            self.validate(receipt)

    def test_empty_and_invalid_offsets_fail(self):
        for positions in ({}, {'0': True}, {'0': -1}, {'0': 1.0}):
            with self.subTest(positions=positions), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, end_offsets=positions))

    def test_non_integer_and_negative_delta_versions_fail(self):
        for value in (True, 7.0, -1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, delta_version=value))

    def test_unpinned_inputs_fail(self):
        for field in ('action_topic', 'delta_uri'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, **{field: ''}))

    def test_publish_cannot_start_without_execute(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--publish'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--publish requires --execute', result.stderr)
        self.assertNotIn('ModuleNotFoundError', result.stderr)

    def test_execution_requires_boundary_receipt_before_spark_import(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--execute'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Pinned Delta version and verified boundary receipt required', result.stderr)
        self.assertNotIn('ModuleNotFoundError', result.stderr)

    def test_launcher_preview_does_not_create_a_job_or_copy_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            receipt = base / 'receipt.json'
            receipt.write_text(json.dumps(self.receipt), encoding='utf8')
            template = {'metadata': {'name': 'test', 'labels': {}}, 'spec': {
                'template': {'spec': {'containers': [{'name': 'batch'}]}}}}
            (base / 'publisher-check-r2.job.json').write_text(json.dumps(template), encoding='utf8')
            with patch.object(launcher, 'BASE', base), patch.object(sys, 'argv', ['start_publication.py', '--receipt', str(receipt)]), patch.object(launcher.subprocess, 'run') as run, redirect_stdout(StringIO()) as stdout:
                launcher.main()
            run.assert_not_called()
            self.assertFalse(json.loads(stdout.getvalue())['creates_job'])
            job = json.loads((base / 'data01-publish-20191102-a1.job.json').read_text())
            self.assertIn('--execute --publish', job['spec']['template']['spec']['containers'][0]['command'][2])

    def test_launcher_rejects_another_run_before_start(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / 'receipt.json'
            receipt.write_text(json.dumps(dict(self.receipt, run_id='another-run')), encoding='utf8')
            with patch.object(sys, 'argv', ['start_publication.py', '--receipt', str(receipt), '--start']), patch.object(launcher.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    launcher.main()
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
