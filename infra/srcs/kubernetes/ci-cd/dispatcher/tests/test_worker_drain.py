"""Exercise the worker drain protocol without a cluster or deployment credentials."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_release import ARGO
import policy_checks
import worker_drain


class WorkerSelection(unittest.TestCase):
    def setUp(self):
        self.cd = Mock()
        self.cd.need.side_effect = lambda ok, message: None if ok else self.fail(message)
        self.deployment = dict(metadata=dict(uid='dep'), spec=dict(replicas=1, strategy={'type': 'Recreate'}))
        owner = dict(controller=True, kind='Deployment', uid='dep')
        self.rs = dict(metadata=dict(uid='rs', ownerReferences=[owner]))
        parent = dict(controller=True, kind='ReplicaSet', name='worker-rs', uid='rs')
        self.pod = dict(metadata=dict(uid='new', name='worker', ownerReferences=[parent]),
                        status=dict(phase='Running', conditions=[dict(type='Ready', status='True')],
                                    containerStatuses=[dict(name='cart-worker', containerID='running')]))
        self.old = dict(metadata=dict(uid='old'), status=dict(phase='Failed', reason='Evicted'))

    def test_drain_selects_only_the_replacement_worker(self):
        self.cd.get.side_effect = [self.deployment, dict(items=[self.old, self.pod]), self.rs]
        self.assertEqual(worker_drain.current(self.cd, 'cart-worker')['uid'], 'new')

    def test_drain_blocks_an_unready_replacement(self):
        self.pod['status']['conditions'][0]['status'] = 'False'
        self.cd.get.side_effect = [self.deployment, dict(items=[self.pod]), self.rs]
        with self.assertRaisesRegex(AssertionError, 'worker pod not ready'):
            worker_drain.current(self.cd, 'cart-worker')


class Drain(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / 'cd'
        self.folder.mkdir()
        self.pod_dir = self.root / 'pod'
        self.pod_dir.mkdir()
        self.identity = {'name': 'cart-worker-test', 'uid': 'pod-id', 'container': 'container-id'}
        self.app = 'cart-worker'
        self.cd = Mock()
        self.cd.need.side_effect = lambda ok, message: None if ok else self.fail(message)
        self.enterContext(patch.object(worker_drain, 'current', return_value=self.identity))
        self.cd.kube.side_effect = self.control
        self.cd.get.return_value = {'items': [dict(metadata={'name': 'cart-worker-test', 'uid': 'pod-id'},
            status={'containerStatuses': [{'name': self.app, 'containerID': 'container-id'}]})]}
        (self.pod_dir / 'ready').touch()

    def control(self, *args, body):
        self.assertIn(self.identity['name'], args)
        script = body.replace("Path('/tmp/team5-worker-drain')", f'Path({str(self.pod_dir)!r})')
        return subprocess.check_output([sys.executable, '-B', '-c', script, *args[-2:]], text=True)

    def test_ack_must_belong_to_exact_pod_and_token(self):
        request = self.pod_dir / 'request'
        ack = self.pod_dir / 'ack'
        ack.write_text('old acknowledgement', encoding='ascii')

        def finish(_):
            self.assertFalse(ack.exists())
            ack.write_bytes(request.read_bytes())

        with patch.object(worker_drain, 'sleep', side_effect=finish):
            worker_drain.wait(self.cd, self.folder, self.app)
        worker_drain.verify(self.cd, self.folder, self.app)
        worker_drain.current.return_value = dict(self.identity, container='restarted')
        with self.assertRaisesRegex(AssertionError, 'no longer drained'):
            worker_drain.verify(self.cd, self.folder, self.app)
        self.assertFalse(worker_drain.cleanup(self.cd, self.folder, set()))
        self.assertFalse(request.exists())

    def test_timeout_releases_only_owned_request(self):
        with patch.object(worker_drain, 'monotonic', side_effect=[0, worker_drain.WAIT_SECONDS + 1]), \
                self.assertRaises(policy_checks.Deferred):
            worker_drain.wait(self.cd, self.folder, self.app)
        request = self.pod_dir / 'request'
        self.assertTrue(request.exists())
        self.assertFalse(worker_drain.cleanup(self.cd, self.folder, {self.app}))
        self.assertTrue(request.exists())
        self.assertFalse(worker_drain.cleanup(self.cd, self.folder, set()))
        self.assertFalse(request.exists())

    def test_evicted_worker_needs_no_resume_command(self):
        path = worker_drain.requested(self.folder, self.app, self.identity)
        path.write_text(json.dumps(dict(app=self.app, pod=self.identity, token='a'*32)), encoding='utf8')
        self.cd.get.return_value['items'][0]['status'].update(phase='Failed', reason='Evicted')
        self.assertFalse(worker_drain.cleanup(self.cd, self.folder, set()))
        self.cd.kube.assert_not_called()

    def test_changed_or_gone_pod_is_not_resumed(self):
        path = worker_drain.requested(self.folder, self.app, self.identity)
        path.write_text(json.dumps(dict(app=self.app, pod=self.identity, token='a'*32)), encoding='utf8')
        for rows in ([], [{'metadata': {'uid': 'other'}}]):
            self.cd.get.return_value = {'items': rows}
            self.assertFalse(worker_drain.cleanup(self.cd, self.folder, set()))
        self.cd.kube.assert_not_called()

    def test_release_snapshots_then_drains_all_workers_before_sync(self):
        shell = (ARGO / 'deploy-image.sh').read_text(encoding='utf8')
        self.assertLess(shell.index('checkpoint save'), shell.index('checkpoint drain'))
        self.assertLess(shell.index('checkpoint drain'), shell.index('checkpoint start'))
        self.assertLess(shell.index('checkpoint start'), shell.index('echo "Sync $app'))
