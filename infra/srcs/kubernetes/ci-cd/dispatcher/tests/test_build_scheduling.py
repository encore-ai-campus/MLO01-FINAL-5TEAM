"""Offline scheduling contract for the shared, disposable Docker agent."""
from pathlib import Path
import unittest

import yaml


AGENT = Path(__file__).resolve().parents[2] / 'ml/ml-build-agent.yaml'


class BuildScheduling(unittest.TestCase):
    def setUp(self):
        self.pod = yaml.safe_load(AGENT.read_bytes())['spec']

    def test_scheduler_can_select_multiple_build_workers(self):
        self.assertNotIn('nodeName', self.pod)
        self.assertNotIn('kubernetes.io/hostname', self.pod.get('nodeSelector', {}))
        affinity = self.pod['affinity']['nodeAffinity']
        required = affinity['requiredDuringSchedulingIgnoredDuringExecution']
        term, = required['nodeSelectorTerms']
        hosts, = term['matchExpressions']
        self.assertEqual(hosts['key'], 'kubernetes.io/hostname')
        self.assertEqual(hosts['operator'], 'In')
        self.assertEqual(set(hosts['values']), {'k8s-01', 'k8s-03', 'k8s-04'})

    def test_build_reserves_resources_and_uses_private_storage(self):
        containers = {item['name']: item for item in self.pod['containers']}
        requests = {name: item['resources']['requests'] for name, item in containers.items()}
        self.assertEqual(requests['docker'], {'cpu': '1', 'memory': '1Gi', 'ephemeral-storage': '10Gi'})
        self.assertEqual(requests['jnlp'], {'cpu': '250m', 'memory': '512Mi'})
        self.assertEqual(requests['python'], {'cpu': '250m', 'memory': '256Mi'})
        self.assertEqual(self.pod['volumes'], [{'name': 'docker-data', 'emptyDir': {'sizeLimit': '12Gi'}}])
        self.assertIs(self.pod['automountServiceAccountToken'], False)
