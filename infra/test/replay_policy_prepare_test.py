"""Offline tests for both replay preparation paths."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra.srcs.kubernetes.replay import start
from infra.srcs.support.rustfs.fallback_read_policy import SID, ROOT


class ReplayPolicyPreparation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.policy = root / 'existing.json'
        self.original = {'Version': '2012-10-17', 'Statement': [
            {'Sid': 'Existing', 'Effect': 'Allow', 'Action': ['s3:GetObject'],
             'Resource': [ROOT + 'nov-full-20261212/*']}]}
        self.policy.write_text(json.dumps(self.original))
        self.output = root / 'review.json'
        self.job = root / 'job.yaml'
        self.job.write_text("""apiVersion: batch/v1
kind: Job
metadata: {name: event-replay-sample}
spec:
  template:
    spec:
      initContainers: [{name: verify-full-input}]
      containers:
        - name: producer
          envFrom: [{configMapRef: {name: sample-run}}]
""")
        mock = patch('subprocess.Popen', side_effect=AssertionError('External command'))
        mock.start()
        self.addCleanup(mock.stop)

    def render(self, *args):
        start.launch(start.parse_args(['sample', '--policy', str(self.policy),
                                       '--output', str(self.output), *args]))
        data = json.loads(self.output.read_bytes())
        self.assertEqual(json.loads(self.policy.read_bytes()), self.original)
        self.assertEqual(data['Statement'][0], self.original['Statement'][0])
        grant = data['Statement'][1]
        self.assertEqual(grant['Sid'], SID)
        self.assertEqual(grant['Action'], ['s3:GetObject'])
        self.assertTrue(all(k.startswith(ROOT + 'sample/') and '*' not in k for k in grant['Resource']))
        return grant['Resource']

    def test_standalone(self):
        version = 'pop-20191102T000000Z-r1'
        keys = self.render('--version', version, '--version', version)
        self.assertEqual(len(keys), 3)
        self.assertIn(ROOT + 'sample/manifest.json', keys)

    def test_long(self):
        keys = self.render('--long-job', str(self.job), '--start-date', '2019-11-01',
                           '--end-date', '2019-11-30')
        self.assertEqual(len(set(keys)), 60)
        self.assertIn(ROOT + 'sample/pop-20191102T000000Z-r1/popular.json', keys)
        self.assertIn(ROOT + 'sample/pop-20191201T000000Z-r1/popular.json.sha256', keys)
        self.assertNotIn(ROOT + 'sample/manifest.json', keys)

    def test_reject_other_run(self):
        self.job.write_text(self.job.read_text().replace('sample-run', 'other-run'))
        with self.assertRaises(ValueError):
            self.render('--long-job', str(self.job), '--version', 'pop-20191102T000000Z-r1')
        self.assertFalse(self.output.exists())

    def test_existing_file_preserved(self):
        self.output.write_text('keep')
        with self.assertRaises(FileExistsError):
            self.render('--version', 'pop-20191102T000000Z-r1')
        self.assertEqual(self.output.read_text(), 'keep')

    def test_missing_grant_never_starts(self):
        with self.assertRaisesRegex(ValueError, 'missing grants'):
            start.launch(start.parse_args(['sample', '--policy', str(self.policy),
                                           '--version', 'pop-20191102T000000Z-r1', '--start']))

    def test_missing_end_date(self):
        with self.assertRaises(ValueError):
            self.render('--start-date', '2019-11-01')
        self.assertFalse(self.output.exists())
