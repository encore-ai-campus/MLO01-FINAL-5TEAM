"""Offline CD inventory tests. No real remotes or persistent volumes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[2] / 'argocd'), str(Path(__file__).resolve().parents[1])]
import baseline as b
import success

SHA = 'a' * 40
MAIN = 'b' * 40
IMAGE = 'seonghyeonjo2/final-project:api-sha-aaaaaaa@sha256:' + 'c' * 64


class BaselineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ci = Path(tmp.name) / 'ci'
        self.cd = Path(tmp.name) / 'cd'
        self.ci.mkdir()
        self.cd.mkdir()
        success.update(self.ci, 'ci', 25, {'backend': success.receipt(SHA, IMAGE)})
        self.row = success.read(self.ci / 'success.json', 'ci')['services']['backend']
        self.images = {'fastapi': IMAGE}
        for obj, name, value in [(b.gitops_main, 'check_app', 'uid'), (b.rollout, 'rendered_images', self.images),
                                 (b.rollout, 'inspect_deploy', (self.images, [], {})), (subprocess, 'run', None)]:
            mock = patch.object(obj, name, return_value=value)
            if name == 'inspect_deploy':
                self.inspect_patch = mock
            self.addCleanup(mock.stop)
            setattr(self, name, mock.start())

    def execute(self, mode='preview', ref=lambda: MAIN):
        return b.initialize(self.ci, self.cd, mode, 2, SHA, ref)

    def test_preview_record_and_recheck(self):
        web = success.receipt(SHA, IMAGE.replace('api-sha', 'web-sha'))
        success.update(self.ci, 'ci', 26, {'frontend': web})
        before = (self.ci / 'success.json').read_bytes()
        plan = self.execute()
        self.assertEqual(list(self.cd.iterdir()), [])
        self.assertEqual(set(plan['services']), {'backend'})
        self.assertIn('frontend', plan['skipped'])
        self.execute(plan['sha256'])
        result = success.read(self.cd / 'success.json', 'cd')['services']['backend']
        self.assertEqual((result['build'], result['baseline']['ci_build']), (2, 25))
        self.assertEqual((self.ci / 'success.json').read_bytes(), before)
        self.assertEqual(success.undeployed(self.ci, self.cd, SHA, set())['images'], {'web': ['frontend']})
        with self.assertRaises(ValueError):
            self.execute(plan['sha256'])

    def test_old_source_zero_and_pending(self):
        self.check_app.side_effect = RuntimeError('wrong source')
        plan = self.execute()
        self.assertFalse(plan['services'])
        with self.assertRaises(ValueError):
            self.execute(plan['sha256'])
        (self.cd / 'pending-cd.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.execute()
        with self.assertRaises(ValueError):
            success.update(self.cd, 'cd', 2, {'backend': self.row}, initial_only=True)
        self.assertFalse((self.cd / 'success.json').exists())

    def test_changed_plan_or_ci_or_main(self):
        plan = self.execute()
        with self.assertRaises(ValueError):
            self.execute('0' * 64)
        with self.assertRaises(ValueError):
            self.execute(plan['sha256'], iter([MAIN, SHA]).__next__)

        def changed():
            success.update(self.ci, 'ci', 26, {'backend': success.receipt(SHA, IMAGE)})
            return MAIN

        calls = iter([lambda: MAIN, changed])
        with self.assertRaisesRegex(ValueError, 'CI changed'):
            self.execute(plan['sha256'], lambda: next(calls)())
        with self.assertRaises(ValueError):
            self.execute(plan['sha256'])
        self.assertFalse((self.cd / 'success.json').exists())

    def test_streams_and_unpublished(self):
        success.update(self.ci, 'ci', 26, {'delta': success.receipt(SHA, IMAGE.replace('api-', 'spark-stream-'))})
        success.update(self.ci, 'ci', 27, {}, deferred={'backend': dict(role='api', commit=MAIN)})
        self.assertFalse(self.execute()['services'])
        self.check_app.assert_not_called()

    def test_runtime_image_ids_without_exec(self):
        self.inspect_patch.stop()
        pod = dict(containers=[dict(name='fastapi', image=IMAGE)])
        obj = dict(metadata=dict(generation=1, name='backend', uid='backend-uid'), spec=dict(replicas=2, template=dict(spec=pod),
                   selector=dict(matchLabels=dict(app='backend'))), status=dict(observedGeneration=1,
                   updatedReplicas=2, availableReplicas=2, readyReplicas=2))
        status = dict(name='fastapi', ready=True, imageID=IMAGE)
        ready = dict(metadata={}, spec=pod, status=dict(
            phase='Running', conditions=[dict(type='Ready', status='True')], containerStatuses=[status]))
        owner = dict(controller=True, kind='Deployment', uid=obj['metadata']['uid'])
        rs = dict(metadata=dict(name='backend-rs', ownerReferences=[owner]), spec=obj['spec'])
        inventory = [obj, dict(items=[ready, ready]), dict(items=[rs])]
        with patch.object(b.rollout, 'get', side_effect=inventory * 2), \
                patch.object(b.rollout, 'kube', side_effect=AssertionError('no exec')):
            self.assertIn('backend', self.execute()['services'])
            status['imageID'] = 'sha256:' + 'd' * 64
            self.assertFalse(self.execute()['services'])

    def test_template_and_training(self):
        for target, key in [('replay', 'job.yaml'), ('airflow-worker-release', 'gitCommit')]:
            name = b.release.TEMPLATES.get(target, target)
            data = {'image': IMAGE, key: SHA if key == 'gitCommit' else json.dumps(
                dict(spec=dict(template=dict(spec=dict(containers=[dict(image=IMAGE)])))))}
            doc = dict(kind='ConfigMap', metadata=dict(name=name), data=data)
            with patch.object(b.rollout, 'remote', return_value=json.dumps(doc)), \
                    patch.object(b.rollout, 'get', return_value=doc):
                self.assertEqual(b.verify(target, self.row, MAIN), 'uid')
                data['image'] = 'wrong'
                with self.assertRaises(ValueError):
                    b.verify(target, self.row, MAIN)

    def test_manual_only(self):
        job = Path(b.__file__).with_name('Jenkinsfile').read_text(encoding='utf8')
        gate = job.split('if (params.BASELINE_CD) {')[1].split('def sourceBuild')[0]
        for item in ("env.CD_TRIGGER_ENABLED != 'false'", "env.CD_APPLY_ENABLED != 'false'", "userId != 'admin'",
                     "env.CD_GITOPS_ENABLED != 'true'", 'params.CANDIDATE_JSON', 'return'):
            self.assertIn(item, gate)
        helper = job.split('def baselineCD()')[1]
        self.assertIn('check-controls', helper)
        self.assertIn('team5-gitops-main-read-https', helper)
        self.assertNotIn('main-write', helper)
