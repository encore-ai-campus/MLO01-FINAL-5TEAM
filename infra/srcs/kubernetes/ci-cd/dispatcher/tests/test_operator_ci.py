"""Offline SparkApplication CI contract and publication receipt tests."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import ci
import detect_changes
import operator_ci as op

SHA = 'a' * 40
DIGEST = 'sha256:' + 'b' * 64
TAG = ci.REPO + ':spark-stream-sha-' + SHA[:7]


class OperatorCI(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for stage, _ in op.APPS.values():
            dest = op.manifest(stage, self.root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(op.manifest(stage, HERE.parents[1]).read_bytes())
        self.plan = dict(head=SHA, base='f'*40, files=[], review_required=False, tags={'spark': TAG},
                         ci={'builds': {'spark': 'spark-stream'}, 'checks': ['spark']},
                         cd_candidates={'images': {'spark-stream': ['spark', 'delta']}, 'manifests': []})
        self.candidate = ci.candidate(self.plan, {'spark': DIGEST}, True)
        self.checked = {'commit': SHA, 'apps': op.inputs(self.root)}

    def test_change_selection(self):
        rules = detect_changes.load_rules()
        for path, selected in [('infra/srcs/kubernetes/spark-operator/streaming/delta.yaml', True),
                               ('infra/srcs/kubernetes/ci-cd/argocd/apps/spark-decision.yaml', True),
                               ('infra/test/spark_operator_test.py', True),
                               ('infra/srcs/kubernetes/delta/Dockerfile', True),
                               ('web/store/views.py', False), ('docs/test.md', False)]:
            with self.subTest(path=path):
                plan = detect_changes.plan([path], rules)
                self.assertEqual(op.selected(plan), selected)
                if 'operator' in path:
                    self.assertNotIn('spark', plan['ci']['builds'])

    def test_manual_and_failed_checks(self):
        with patch.object(op.subprocess, 'run') as run:
            self.plan['review_required'] = True
            self.assertIsNone(op.verify(self.plan, self.root))
            self.assertIn('infra.test.spark_operator_test', run.call_args.args[0])
            self.assertTrue(run.call_args.kwargs['check'])
            run.side_effect = subprocess.CalledProcessError(1, 'test')
            with self.assertRaises(subprocess.CalledProcessError):
                op.verify(self.plan, self.root)

    def test_no_auto_activation_or_override(self):
        path = op.manifest('decision', self.root)
        doc = yaml.safe_load(path.read_bytes())
        for edits in [{'suspend': False}, {'image': 'repo:latest'}, {'executor': {'image': 'bad'}},
                      {'sparkConf': {'spark.kubernetes.driver.container.image': 'bad'}}]:
            other = deepcopy(doc)
            other['spec'].update(edits)
            path.write_text(yaml.safe_dump(other), encoding='utf8')
            with self.assertRaises(ValueError):
                op.inputs(self.root)

    def test_bad_receipt_and_drift(self):
        for commit, digest in [(SHA, 'bad'), (SHA, 'sha256:'+'c'*64), ('f'*40, DIGEST)]:
            with self.assertRaises(ValueError):
                op.release(self.checked, self.candidate, commit, digest, self.root)
        path = op.manifest('delta', self.root)
        path.write_bytes(path.read_bytes()+b'\n')
        with self.assertRaises(ValueError):
            op.release(self.checked, self.candidate, SHA, DIGEST, self.root)

    def test_collect_pinned_review_only(self):
        out = self.root / 'out'
        out.mkdir()
        with patch.object(op, 'OUT', out):
            for name, data in [('plan', self.plan), ('candidate', self.candidate)]:
                (out / (name+'.json')).write_text(json.dumps(data), encoding='utf8')
            (out / 'spark.digest').write_text(DIGEST+'\n', encoding='ascii')
            with patch.object(op, 'verify', return_value=self.checked):
                op.main('verify', SHA)
            with patch.object(op, 'manifest', side_effect=lambda stage, root:
                              self.root / 'spark-operator/streaming' / (stage+'.yaml')):
                op.main('collect', SHA)
            self.assertEqual(json.loads((out/'candidate.json').read_bytes()), self.candidate)
            result = json.loads((out/'spark-operator-release.json').read_bytes())
        self.assertEqual(result['mode'], 'review-only')
        self.assertEqual(set(result['applications']), {'spark-decision', 'spark-delta'})
        for app, (stage, name) in op.APPS.items():
            obj = yaml.safe_load(op.manifest(stage, self.root).read_bytes())
            before = deepcopy(obj)
            for step in result['applications'][app]['patch']:
                group, field = step['path'].strip('/').split('/')
                if step['op'] == 'test':
                    self.assertEqual(obj[group][field], step['value'])
                else:
                    self.assertEqual((step['op'], step['path']), ('replace', '/spec/image'))
                    obj[group][field] = step['value']
            before['spec']['image'] = TAG+'@'+DIGEST
            self.assertEqual(obj, before)
