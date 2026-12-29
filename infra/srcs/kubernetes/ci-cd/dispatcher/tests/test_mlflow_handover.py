"""MLflow handover on offline resources and synthetic readback only."""
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from test_release import release, SHA
import activity_probe
import gitops_cutover as cutover
import mlflow_handover as handover
import rollout
import service_probe


REV = 'b' * 40
TAG = release.images.REPO + ':mlflow-v1'
PIN = TAG + '@sha256:' + 'a' * 64


def fixture():
    probe = dict(httpGet=dict(path='/health', port='http'))
    c = dict(name='mlflow', image=PIN, startupProbe=probe, readinessProbe=deepcopy(probe),
             ports=[dict(name='http', containerPort=5000)])
    spec = dict(automountServiceAccountToken=False, imagePullSecrets=[dict(name='pull')], containers=[c])
    labels = dict(app='mlflow')
    template = dict(metadata=dict(labels=labels.copy()), spec=spec)
    dep = dict(kind='Deployment', metadata=dict(name='mlflow'),
               spec=dict(selector=dict(matchLabels=labels.copy()), strategy=dict(type='Recreate'), template=template))
    service = dict(kind='Service', metadata=dict(name='mlflow'), spec=dict(
        selector=labels.copy(), ports=[dict(name='http', port=5000, targetPort='http')]))
    return [dep, service]


def owner(kind, uid):
    return [dict(kind=kind, uid=uid, controller=True)]


def inventory(rendered):
    dep, service = deepcopy(rendered)
    dep['metadata'].update(uid='dep', generation=1)
    dep['status'] = dict(readyReplicas=1, availableReplicas=1, updatedReplicas=1, observedGeneration=1)
    c = dep['spec']['template']['spec']['containers'][0]
    c['image'] = TAG
    c['readinessProbe']['httpGet']['scheme'] = 'HTTP'
    c['readinessProbe']['periodSeconds'] = 10
    service['metadata'].update(uid='svc')
    service['spec']['ports'][0]['protocol'] = 'TCP'
    rs = dict(kind='ReplicaSet', metadata=dict(uid='rs', ownerReferences=owner('Deployment', 'dep')))
    status = dict(name='mlflow', ready=True, imageID=PIN, containerID='container-1')
    pod = dict(kind='Pod', metadata=dict(uid='pod', name='tracking', ownerReferences=owner('ReplicaSet', 'rs')),
               status=dict(phase='Running', conditions=[dict(type='Ready', status='True')], containerStatuses=[status]))
    ep = dict(conditions=dict(ready=True), targetRef=dict(kind='Pod', namespace='default', uid='pod', name='tracking'))
    meta = dict(labels={'kubernetes.io/service-name': 'mlflow'}, ownerReferences=owner('Service', 'svc'))
    route = dict(kind='EndpointSlice', metadata=meta, ports=[dict(name='http', port=5000)], endpoints=[ep])
    return dict(kind='List', items=[dep, service, rs, pod, route])


def proof(snapshot):
    return dict(snapshot=snapshot, experiment_sha256='c' * 64, artifact_sha256='d' * 64,
                tracking_idle=True, tasks_idle=True, training_idle=True, store=True,
                writes_paused=True, locks_held=True, image_available=True, secret_refs_verified=True)


class Handover(unittest.TestCase):
    def setUp(self):
        self.docs = fixture()
        self.live = inventory(self.docs)
        self.dep, self.service, _, self.pod, self.route = self.live['items']
        self.spec = self.dep['spec']['template']['spec']
        self.container = self.spec['containers'][0]
        self.repo = dict(repo=release.GITOPS_URL, project='default', type='git',
                         connectionState=dict(status='Successful'))
        self.app = cutover.operation('stage', cutover.registrations()['mlflow'], {}, self.repo)
        self.app['metadata'].update(uid='app', resourceVersion='82', namespace='argocd')
        source = self.app['spec']['source']
        self.app['status'] = dict(health=dict(status='Healthy'), sync=dict(
            status='Synced', revision=REV, comparedTo=dict(source=source)),
            history=[dict(source=source, revision=REV)],
            operationState=dict(phase='Succeeded', syncResult=dict(revision=REV)))

    def cli(self, action, evidence=None):
        apps = dict(kind='ApplicationList', metadata={}, items=[self.app])
        with tempfile.TemporaryDirectory() as tmp:
            cmd = ['tool', action, '--app', 'mlflow', '--revision', REV]
            files = {'live': self.live, 'repo': self.repo, 'rendered': self.docs}
            if evidence:
                files['mlflow-evidence'] = evidence
            for key, obj in files.items():
                path = Path(tmp) / key
                path.write_text(yaml.safe_dump_all(obj) if key == 'rendered' else json.dumps(obj))
                cmd.extend(['--' + key, str(path)])
            with patch('sys.stdin', StringIO(json.dumps(apps))), patch('sys.argv', cmd), \
                    patch('sys.stdout', new_callable=StringIO) as out:
                cutover.main()
                return out.getvalue()

    def snapshot(self):
        return json.loads(self.cli('mlflow-baseline'))

    def replace(self):
        before = proof(self.snapshot())
        self.container['image'] = PIN
        self.pod['metadata']['uid'] = 'new'
        self.pod['status']['containerStatuses'][0]['containerID'] = 'container-2'
        self.route['endpoints'][0]['targetRef']['uid'] = 'new'
        return dict(before=before, after=proof(self.snapshot()))

    def test_first_sync_is_review_only(self):
        before = self.snapshot()
        self.assertEqual(before['mode'], 'review-only')
        self.assertEqual(before['image'], PIN)
        self.assertFalse(before['declaration_match'])
        self.assertNotIn('secret', json.dumps(before))
        self.assertIn('no sync', self.cli('mlflow-preflight', dict(before=proof(before))))
        with self.assertRaisesRegex(ValueError, 'mlflow.mlflow.image'):
            self.cli('compare')
        with self.assertRaises(ValueError):
            self.cli('enable', dict(before=proof(before), after=proof(before)))

    def test_preflight_only_for_manual_main_without_an_active_operation(self):
        evidence = dict(before=proof(self.snapshot()))
        self.app['status']['sync']['status'] = 'OutOfSync'
        self.app['status'].pop('history')
        self.app['status'].pop('operationState')
        self.assertIn('no sync', self.cli('mlflow-preflight', evidence))
        for obj, key, value in [(self.app['spec']['syncPolicy'], 'automated', {}),
                                (self.app['status']['sync'], 'revision', 'c' * 40),
                                (self.app['status'], 'operationState', dict(phase='Running')),
                                (self.app['status'], 'conditions', [dict(type='ComparisonError')])]:
            with self.subTest(key=key), patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                self.cli('mlflow-preflight', evidence)
        self.live['items'].append(dict(kind='HorizontalPodAutoscaler', metadata=dict(name='hpa'),
                                       spec=dict(scaleTargetRef=dict(name='mlflow'))))
        with self.assertRaisesRegex(ValueError, 'autoscaling'):
            self.snapshot()

    def test_drift_is_blocking(self):
        examples = [(self.dep['spec'], 'strategy', dict(type='RollingUpdate')),
                    (self.service['spec'], 'selector', dict(app='foreign')),
                    (self.service['spec'], 'clusterIP', 'None'),
                    (self.service['spec'], 'ports', []),
                    (self.spec, 'imagePullSecrets', []), (self.spec, 'automountServiceAccountToken', True),
                    (self.container, 'ports', []), (self.container, 'readinessProbe', dict(httpGet={})),
                    (self.container, 'image', TAG + '2'), (self.container, 'args', ['different'])]
        for target, key, value in examples:
            with self.subTest(key=key), patch.dict(target, {key: value}), self.assertRaises(ValueError):
                self.snapshot()
        self.live['items'].remove(self.service)
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_runtime_owner_and_digest_required(self):
        ep = self.route['endpoints'][0]
        status = self.pod['status']['containerStatuses'][0]
        for target, key, value in [(ep['targetRef'], 'uid', 'stale'), (ep['conditions'], 'ready', False),
                                   (status, 'imageID', 'sha256:' + 'f' * 64),
                                   (self.route['metadata'], 'ownerReferences', owner('Service', 'foreign'))]:
            with self.subTest(key=key), patch.dict(target, {key: value}), self.assertRaises(ValueError):
                self.snapshot()
        ending = deepcopy(self.pod)
        ending['metadata'].update(uid='old', deletionTimestamp='now')
        self.live['items'].append(ending)
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_preflight_requires_all_proofs(self):
        snapshot = self.snapshot()
        evidence = proof(snapshot)
        for key in evidence:
            with self.subTest(key=key), patch.dict(evidence, {key: False if evidence[key] is True else ''}), \
                    self.assertRaises(ValueError):
                handover.proof_for(snapshot, evidence)

    def test_activation_and_stale_readback(self):
        evidence = self.replace()
        self.assertEqual(json.loads(self.cli('enable', evidence))[-1]['path'], '/spec/syncPolicy/automated')
        with self.assertRaisesRegex(ValueError, 'mlflow-evidence'):
            self.cli('enable')
        for obj, key, value in [(evidence['before']['snapshot'], 'revision', 'a' * 40),
                                (evidence['after']['snapshot'], 'container', 'old'),
                                (evidence['after'], 'artifact_sha256', 'e' * 64),
                                (self.app['status'], 'history', []),
                                (self.app['status']['operationState'], 'phase', 'Failed'),
                                (self.app['status']['sync'], 'status', 'OutOfSync')]:
            with self.subTest(key=key), patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                self.cli('enable', evidence)

    def test_recovery_bound_to_candidate_and_exact_base(self):
        with patch.dict(os.environ, CD_RECOVERY_PAIRS=json.dumps({'mlflow': [SHA, REV]})):
            rollout.require_recovery(['mlflow'], SHA, REV)
            for candidate, base in ((REV, SHA), (SHA, SHA), (REV, REV)):
                with self.assertRaisesRegex(RuntimeError, 'mlflow'):
                    rollout.require_recovery(['mlflow'], candidate, base)

    def test_tracking_unreadable_or_busy(self):
        page = json.dumps(dict(experiments=[dict(experiment_id='0')]))
        for result in ('{"runs":null}', '{"runs":{}}', '{"next_page_token":null}'):
            with patch.object(activity_probe, 'request', side_effect=[page, result, '{}']), self.assertRaises(ValueError):
                activity_probe.tracking_idle()
        with patch.object(activity_probe, 'request', side_effect=[page, '{}', '{"runs":[{}]}']):
            self.assertFalse(activity_probe.tracking_idle())
        with patch.object(activity_probe, 'request', side_effect=[page, '{}', '{"runs":[]}']):
            self.assertTrue(activity_probe.tracking_idle())

    def test_health_alone_is_not_a_store_check(self):
        for page in ('{}', '{"experiments":[]}', '{"experiments":[{}]}', '{"experiments":[null]}'):
            with patch.object(service_probe, 'request', side_effect=['OK', page]), self.assertRaises(ValueError):
                service_probe.mlflow()
        with patch.object(service_probe, 'request', side_effect=['OK', '{"experiments":[{"experiment_id":"0"}]}']):
            self.assertEqual(service_probe.mlflow(), {'store': True})
