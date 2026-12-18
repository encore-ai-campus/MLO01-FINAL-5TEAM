"""Offline wiring checks. Supply Helm output and Argo CRD for full schema checks."""
import os
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'infra/srcs/kubernetes'
OP = BASE / 'spark-operator'
APPS = BASE / 'ci-cd/argocd/apps'
RENDER = os.getenv('SPARK_HELM_RENDER')
ARGO = os.getenv('ARGO_APPLICATION_CRD')


def read(path):
    return yaml.safe_load(Path(path).read_text(encoding='utf-8'))


def validate(crd, obj):
    from jsonschema import Draft4Validator

    group, version = obj['apiVersion'].split('/')
    assert group == crd['spec']['group'] and obj['kind'] == crd['spec']['names']['kind']
    schema = next(v for v in crd['spec']['versions'] if v['name'] == version)['schema']['openAPIV3Schema']

    def strict(node):
        if not isinstance(node, dict):
            return
        if 'properties' in node and not node.get('x-kubernetes-preserve-unknown-fields'):
            node.setdefault('additionalProperties', False)
        for child in node.values():
            strict(child)

    strict(schema)
    Draft4Validator(schema).validate(obj)


class OperatorTest(unittest.TestCase):
    def test_manual_sync(self):
        for name in ('operator', 'decision', 'delta'):
            app = read(APPS / f'spark-{name}.yaml')
            self.assertEqual(app['metadata']['namespace'], 'argocd')
            self.assertNotIn('automated', app['spec'].get('syncPolicy', {}))
        chart, git = read(APPS / 'spark-operator.yaml')['spec']['sources']
        self.assertEqual(chart['targetRevision'], '2.6.1')
        self.assertEqual(git['targetRevision'], 'dev')
        self.assertEqual(chart['helm']['valueFiles'], [
            '$' + git['ref'] + '/' + (OP / 'values.yaml').relative_to(ROOT).as_posix()])

    def test_streaming(self):
        for name in ('decision', 'delta'):
            app = read(APPS / f'spark-{name}.yaml')['spec']
            src = app['source']
            self.assertEqual(src['targetRevision'], 'dev')
            self.assertEqual(list((ROOT / src['path']).glob(src['directory']['include'])),
                             [OP / 'streaming' / f'{name}.yaml'])
            obj = read(OP / 'streaming' / f'{name}.yaml')
            self.assertEqual(obj['metadata']['namespace'], app['destination']['namespace'])
            s = obj['spec']
            self.assertIs(s['suspend'], True)
            self.assertEqual(s['arguments'][:2], ['--stage', name])
            self.assertRegex(s['image'], r'@sha256:[a-f0-9]{64}$')
            self.assertEqual(s['restartPolicy']['type'], 'OnFailure')
            self.assertEqual(s['executor']['instances'], 2)
            self.assertEqual(s['driver']['volumeMounts'], s['executor']['volumeMounts'])
            self.assertEqual({v['name'] for v in s['volumes']},
                             {m['name'] for m in s['driver']['volumeMounts']})
            env = {e['name'] for e in s['driver']['env']}
            for arg in s['arguments']:
                if arg.startswith('$('):
                    self.assertIn(arg[2:-1], env)

    @unittest.skipUnless(RENDER and ARGO, 'Set SPARK_HELM_RENDER and ARGO_APPLICATION_CRD')
    def test_release_schemas(self):
        docs = [d for d in yaml.safe_load_all(Path(RENDER).read_text(encoding='utf-8')) if d]
        objects = {(d['kind'], d['metadata']['name'], d['metadata'].get('namespace')) for d in docs}
        self.assertIn(('ServiceAccount', 'team5-spark-driver', 'default'), objects)
        self.assertIn(('RoleBinding', 'team5-spark-driver', 'default'), objects)
        for component in ('controller', 'webhook'):
            target = read(APPS / 'spark-operator.yaml')['spec']['destination']['namespace']
            deployment = next(d for d in docs if d['kind'] == 'Deployment'
                              and d['metadata']['name'] == 'spark-operator-' + component)
            self.assertEqual(deployment['metadata'].get('namespace', target), 'spark-operator')
        crd = next(d for d in docs if d['metadata']['name'] == 'sparkapplications.sparkoperator.k8s.io')
        for path in (OP / 'test/pi.yaml', *(OP / 'streaming').glob('*.yaml')):
            validate(crd, read(path))
        for path in APPS.glob('spark-*.yaml'):
            validate(read(ARGO), read(path))
        for rule in read(APPS / 'spark-operator.yaml')['spec']['ignoreDifferences']:
            self.assertIn((rule['kind'], rule['name'], None), objects)
