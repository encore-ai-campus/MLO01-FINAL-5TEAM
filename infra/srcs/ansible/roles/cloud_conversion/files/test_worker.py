import copy
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import worker


class ConversionTest(unittest.TestCase):
    def setUp(self):
        srcs = Path(__file__).resolve().parents[4]
        template = yaml.safe_load((srcs / 'kubernetes/conversion-request-worker/deployment.yaml').read_text())
        brokers = [f'10.0.0.{i}:9092' for i in range(1, 4)]
        doc = copy.deepcopy(template)
        container = doc['spec']['template']['spec']['containers'][0]
        container['image'] = 'seonghyeonjo2/final-project:conversion-worker-sha-1234567@sha256:' + 'a' * 64
        values = [','.join(brokers), 'http://backend/internal/conversion-predictions',
                  'rec_conversion_request', 'rec_conversion_request_failed', 'rec_conversion_request']
        container['env'] = [dict(name=k['name'], value=v) for k, v in zip(container['env'], values, strict=True)]
        self.data = dict(worker=doc, brokers=brokers, template=template)
        self.calls = []
        self.versions = {'a': 'conversion-2026.12.03-1', 'b': 'conversion-2026.12.03-1'}
        mock = patch.object(worker, 'kube', self.kube)
        mock.start()
        self.addCleanup(mock.stop)

    def kube(self, *args, body=None):
        self.calls.append(args[0])
        if args[0] == 'exec':
            return json.dumps([self.versions[args[1]], 'e' * 64])
        if args[0] == 'apply':
            self.assertEqual(json.loads(body), self.data['worker'])
            return 'deployment created'
        if args[0] == 'rollout':
            return ''
        if args[1] == 'deployment/backend':
            return json.dumps({'spec': {'replicas': 2}})
        if args[1] == 'pods':
            ready = dict(conditions=[dict(type='Ready', status='True')])
            return json.dumps(dict(items=[dict(metadata=dict(name=n), status=ready) for n in self.versions]))
        return json.dumps(dict(self.data['worker'], status=dict(readyReplicas=1)))

    def test_setup_order(self):
        self.assertEqual(worker.run('setup', self.data), 'changed')
        self.assertEqual(self.calls[:self.calls.index('apply')].count('exec'), 2)

    def test_verify_never_applies(self):
        self.assertEqual(worker.run('verify', self.data), 'verified')
        self.assertNotIn('apply', self.calls)

    def test_absent_backend(self):
        with patch.object(worker, 'kube', return_value='') as kube:
            self.assertEqual(worker.run('setup', self.data), 'deferred')
            kube.assert_called_once()

    @patch('worker.time.sleep')
    def test_different_models(self, _sleep):
        self.versions['b'] = 'conversion-2026.12.03-2'
        with self.assertRaises(ValueError):
            worker.run('all', self.data)
        self.assertNotIn('apply', self.calls)

    @patch('worker.time.sleep')
    def test_probe_failure(self, _sleep):
        with patch.object(worker, 'check_models', side_effect=subprocess.CalledProcessError(1, 'exec')):
            with self.assertRaises(ValueError):
                worker.run('all', self.data)
        self.assertNotIn('apply', self.calls)

    def test_wrong_brokers(self):
        self.data['brokers'][0] = '192.168.0.237:9092'
        with self.assertRaises(ValueError):
            worker.run('contract', self.data)
        self.assertFalse(self.calls)


if __name__ == '__main__':
    unittest.main()
