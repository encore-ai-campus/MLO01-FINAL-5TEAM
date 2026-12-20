"""Offline GitOps preview using the real CI candidate and Git objects."""
import subprocess
import unittest
from unittest.mock import patch

import yaml

from test_release import receipt, release
import gitops


class GitOpsTest(unittest.TestCase):
    def setUp(self):
        self.head = gitops.git('rev-parse', 'HEAD').strip()

    def test_candidate_to_patch(self):
        candidate = receipt('frontend', 'backend', 'conversion-worker', 'ml', sha=self.head)
        diff = gitops.preview(candidate, self.head)
        self.assertEqual(diff.count('--- a/'), 5)
        for role, count in [('web', 3), ('api', 1), ('conversion-worker', 1), ('ml-train', 1)]:
            self.assertEqual(diff.count(candidate['images'][role]['image']), count)
        self.assertIn('gitCommit: "' + self.head + '"', diff)
        self.assertNotIn('image: nginx:', diff)
        subprocess.run(['git', 'apply', '--check', '--cached', '-'], cwd=release.ROOT,
                       input=diff.encode(), check=True)

    def test_ml_release_and_retry(self):
        candidate = receipt('ml', sha=self.head)
        target, ops = release.updates('airflow-worker-release', candidate['images']['ml-train']['image'])[0]
        source = (release.K8S / 'airflow/worker-release.yaml').read_text()
        changed = gitops.render(source, target, ops)
        self.assertEqual(yaml.safe_load(changed)['data']['gitCommit'], self.head)
        self.assertEqual(gitops.render(changed, target, ops), changed)
        with patch.object(gitops, 'git', side_effect=[self.head, changed]):
            self.assertEqual(gitops.preview(candidate, self.head), '')

    def test_reject_partial_or_stale(self):
        for candidate in (receipt('ml'), receipt('ml', sha=self.head, manifests=['backend']),
                          receipt('spark', sha=self.head)):
            with self.assertRaises(ValueError):
                gitops.preview(candidate, self.head)
        candidate = receipt('ml', sha=self.head)
        candidate['images']['ml-train']['image'] += 'x'
        with self.assertRaises(ValueError):
            gitops.preview(candidate, self.head)

    def test_layout_guard(self):
        candidate = receipt('frontend', sha=self.head)
        target, ops = release.updates('frontend', candidate['images']['web']['image'])[0]
        source = (release.K8S / 'frontend/deployment.yaml').read_text()
        with self.assertRaises(ValueError):
            gitops.render(source.replace('name: django', 'name: envoy'), target, ops)
