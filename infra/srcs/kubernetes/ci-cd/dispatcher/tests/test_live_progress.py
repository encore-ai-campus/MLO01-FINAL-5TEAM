"""Offline single-writer ownership and progress after retained Spark handoff."""
import os
import unittest
from unittest.mock import Mock, patch

from test_release import SHA, release
import live_guard


class LiveProgress(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CD_LIVE_DECISION_RUN_ID='demo', CD_STREAM_RUN_ID='other'))
        image = release.images.REPO + ':data06-sha-abcdef0@sha256:' + 'a' * 64
        container = dict(name='live-decision', image=image)
        self.status = dict(podIP='10.0.0.4', hostIP='192.168.0.5', phase='Running',
                           conditions=[dict(type='Ready', status='True')], containerStatuses=[dict(imageID=image)])
        self.pod = dict(kind='Pod', metadata=dict(name='writer', uid='u', labels=dict(app='live-decision')),
                        spec=dict(containers=[container], nodeName='node1'), status=self.status)
        self.old = dict(kind='Deployment', metadata=dict(name='live-spark-decision'), spec=dict(replicas=0))
        spec = dict(replicas=1, strategy=dict(type='Recreate'), template=dict(spec=self.pod['spec']))
        self.writer = dict(kind='Deployment', metadata=dict(name='live-decision'), spec=spec)
        receipt = dict(run='demo', image=image, broker='b'*64, journal='live-judge-demo', redis_lag=0,
                       spark_lag=0, spark_stopped=True, checkpoint_preserved=True, ingress_paused=True,
                       isolation='read_committed', redis_db=1, spark_next={'0': 5, '1': 13},
                       check_log="LIVE_HANDOFF_CHECKED 18 state_changes 10\nLIVE_HANDOFF_VERIFIED {'0': 5, '1': 13}")
        self.report = dict(run='demo', broker=receipt['broker'], journal=receipt['journal'], owner='10.0.0.4',
                           contract=['demo', *live_guard.TOPICS, 2, 60000, 'demo-kafka-judge'],
                           topic=live_guard.TOPICS[0], output=live_guard.TOPICS[1],
                           bounds=[[1, 5], [2, 13]], cursor=[18, 100, {'0': 5, '1': 13}])
        self.proof = dict(uid='u', revision=SHA, handoff=receipt, report=self.report)

    def activate(self):
        live_guard.activation([self.old, self.writer, self.pod], self.proof, SHA)

    def verify(self, previous=None):
        cd = Mock()
        cd.get.side_effect = [dict(items=[]), self.old, dict(items=[]), self.writer, dict(items=[self.pod])]
        return live_guard.verify(cd, Mock(return_value=self.report), previous)

    def test_node_owner(self):
        self.activate()
        previous = self.verify()
        self.report['owner'] = self.status['hostIP']
        self.activate()
        self.verify(previous)
        for bad in ('192.168.0.6', '', None, 'not-an-ip'):
            with patch.dict(self.report, owner=bad), self.assertRaises(ValueError):
                self.activate()
        for change in (dict(podIP=''), dict(hostIP=None), dict(hostIP='192.168.0.6')):
            with patch.dict(self.status, **change), self.assertRaises(ValueError):
                self.verify()

    def test_progress_only_for_activation(self):
        previous = self.verify()
        self.report.update(bounds=[[1, 7], [2, 13]], cursor=[20, 200, {'0': 7, '1': 13}])
        self.activate()
        with self.assertRaises(ValueError):
            self.verify(previous)
        with patch.dict(self.proof['handoff'], spark_next={'0': 7, '1': 13}), self.assertRaises(ValueError):
            self.activate()

    def test_invalid_progress(self):
        for batch, positions, bounds in (
                (20, {'0': 4, '1': 16}, [[1, 4], [2, 16]]),
                (19, {'0': 6, '1': 13}, [[1, 7], [2, 13]]),
                (20, {'0': 6, '1': 13}, [[1, 6], [2, 13]]),
                (20, {'0': 7, '1': 13}, [[6, 7], [2, 13]]),
                (18, {'0': 18}, [[0, 18]])):
            self.report.update(cursor=[batch, 200, positions], bounds=bounds)
            self.report['contract'][3] = len(bounds)
            with self.subTest(positions=positions, bounds=bounds), self.assertRaises(ValueError):
                self.activate()
