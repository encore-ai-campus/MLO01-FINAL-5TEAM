"""Local Git and success volume fixtures. No external services."""
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml
from test_release import receipt, release, DISPATCH
from test_success import evidence
import recovery
import success


class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.repo = Path(temp.name)

        def git(*args):
            return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                                            '-c', 'commit.gpgsign=false', *args], cwd=cls.repo, text=True).strip()

        git('init', '-q')
        cls.old, cls.head = [], []
        for value in ('good', 'broken'):
            (cls.repo / 'code').write_text(value)
            git('add', 'code')
            git('commit', '-qm', value)
            cls.old, cls.head = cls.head, git('rev-parse', 'HEAD')

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ci = self.root / 'ci'
        self.ci.mkdir()
        self.cd = self.root / 'cd'
        self.cd.mkdir()
        rows = success.published(receipt(feedback=True, sha=self.old))
        success.update(self.ci, 'ci', 8, rows)
        success.update(self.cd, 'cd', 3, rows)
        self.enterContext(patch.object(success, 'ROOT', self.cd))
        self.enterContext(patch.object(success, 'require_mount'))
        self.enterContext(patch.object(release, 'ROOT', self.repo))
        self.enterContext(patch.dict(os.environ, CD_REDEPLOY_ENABLED='true', REDEPLOY_SERVICE='frontend'))

    def request(self, target='frontend'):
        os.environ['REDEPLOY_SERVICE'] = target
        return recovery.candidate(target, self.head, self.cd, self.repo)

    def test_source_pinned_no_ledger_write(self):
        state = (self.ci / 'success.json').read_bytes()
        info = recovery.rebuild('cart-worker', self.ci, self.repo, self.root)
        self.assertEqual(info['job'], 'frontend')
        self.assertEqual(info['localTag'], 'team5-rebuild-local:web-sha-' + self.old[:7])
        with tarfile.open(self.root / 'rebuild.tar') as archive:
            self.assertEqual(archive.extractfile('code').read(), b'good')
        self.assertEqual((self.repo / 'code').read_text(), 'broken')
        self.assertEqual((self.ci / 'success.json').read_bytes(), state)

    def test_only_selected_image_from_cd_even_when_ci_advanced(self):
        success.update(self.ci, 'ci', 9, success.published(receipt('frontend', sha=self.head)))
        request = self.request()
        plan = release.preview(release.build_plan(request, feedback=False))
        self.assertEqual(list(plan['applications']), ['frontend'])
        events = evidence(plan)
        entries = success.deployed(request, plan, events)
        self.assertEqual(list(entries), ['frontend'])
        self.assertEqual(entries['frontend']['commit'], self.head)
        self.assertIn('web-sha-' + self.old[:7] + '@', entries['frontend']['image'])
        events[-1]['state']['frontend']['django'] = request['redeploy']['image'][:-1] + 'a'
        with self.assertRaises(ValueError):
            success.deployed(request, plan, events)

    def test_all_active_targets(self):
        for target in success.read(self.cd / 'success.json', 'cd')['services']:
            with self.subTest(target=target):
                req = self.request(target)
                profile = 'spark-nov-full' if target == 'spark-nov-full' else 'spark'
                plan = release.preview(release.build_plan(req, feedback=True, profile=profile, streams=True))
                self.assertEqual(list(success.deployed(req, plan, evidence(plan))), [target])

    def test_holds_and_missing_feedback(self):
        for target in ('spark', 'redis-consumer', 'delta', 'spark-nov-full', 'feedback-bronze-1216'):
            with self.assertRaises(ValueError):
                release.build_plan(self.request(target), feedback=False)

    def test_tampering_disabled_stale(self):
        req = self.request()
        for changed in (dict(req, manifests=['backend']), dict(req, redeploy=dict(req['redeploy'], build=7))):
            with self.assertRaises(ValueError):
                release.build_plan(changed, feedback=False)
        for key in ('REDEPLOY_SERVICE', 'CD_REDEPLOY_ENABLED'):
            with patch.dict(os.environ, {key: ''}), self.assertRaises(ValueError):
                release.build_plan(req, feedback=False)
        success.update(self.cd, 'cd', 4, success.published(receipt('frontend', sha=self.head)))
        with self.assertRaises(ValueError):
            release.build_plan(req, feedback=False)

    def test_wrong_volume_target_or_role(self):
        for target, folder in [('frontend', self.ci), ('frontend', self.root), ('../bad', self.cd),
                               ('backend frontend', self.cd), ('unknown', self.cd)]:
            with self.assertRaises(ValueError):
                recovery.candidate(target, self.head, folder, self.repo)
        success.update(self.cd, 'cd', 5, {'frontend': success.published(receipt('backend'))['backend']})
        with self.assertRaises(ValueError):
            self.request()

    def test_rebuild_job_has_no_publishing_or_cd(self):
        pod = yaml.safe_load((DISPATCH / 'rebuild/agent.yaml').read_bytes())['spec']
        self.assertTrue(pod['volumes'][0]['persistentVolumeClaim']['readOnly'])
        job = (DISPATCH / 'rebuild/Jenkinsfile').read_text(encoding='utf8')
        for word in ['docker push', 'dockerhub-push', 'argocd-deploy', 'build job:', 'pollSCM']:
            self.assertNotIn(word, job)
