"""Local Spark CD simulations. Only kubectl kustomize reads the temporary base."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'argocd'))
import operator_cd as op
import release
import rollout as cd


SHA = 'a' * 40
IMAGE = op.ci.REPO + ':spark-stream-sha-aaaaaaa@sha256:' + 'b' * 64
CANDIDATE = dict(schema=1, commit=SHA, manifests=[], images={
    'spark-stream': dict(image=IMAGE, targets=['spark', 'delta'])})


class OperatorCD(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.items = op.plan(CANDIDATE)
        self.apps, self.live = {}, {}
        self.calls = []
        self.fail = set()
        for app, (stage, name) in op.ci.APPS.items():
            obj = yaml.safe_load(release.application_file(app).read_bytes())
            obj['metadata'].update(uid=app, resourceVersion='1')
            obj['status'] = dict(history=[dict(revision='c'*40, source=deepcopy(obj['spec']['source']))])
            self.apps[app] = obj
            live = yaml.safe_load(op.ci.manifest(stage, op.ROOT).read_bytes())
            live['metadata'].update(uid=name, resourceVersion='2')
            self.live[name] = live
        self.enterContext(patch.object(cd, 'remote', self.remote))
        self.enterContext(patch.object(cd, 'get', side_effect=lambda kind, *args:
                          deepcopy(self.live[args[0]]) if args else {'items': []}))
        self.enterContext(patch.object(cd, 'audit'))
        self.enterContext(patch.object(cd, 'admission'))
        self.lock = self.enterContext(patch.object(cd, 'swap'))

    def remote(self, cmd, kind, action, app, *args):
        self.assertEqual((cmd, kind), op.ARGO)
        obj = self.apps[app]
        name = op.ci.APPS[app][1]
        if action == 'get':
            return json.dumps(obj)
        if action == 'patch':
            obj['spec']['source'] = json.loads(args[-1])[1]['value']
        elif action == 'manifests':
            doc = deepcopy(self.live[name])
            doc['spec']['image'] = (IMAGE if args[1] == SHA else
                                    op.ci.inputs(op.ROOT)[app]['previous'])
            return json.dumps(doc)
        elif action == 'sync':
            self.assertEqual(args[3], op.GROUP + ':SparkApplication:' + name)
            self.calls.append((app, args[1]))
            if self.calls[-1] in self.fail:
                raise RuntimeError('sync failure')
            self.live[name]['spec'] = json.loads(self.remote(cmd, kind, 'manifests', app, *args))['spec']
            obj['status'].update(health=dict(status='Healthy'), sync=dict(status='Synced'),
                                 operationState=dict(phase='Succeeded', syncResult=dict(revision=args[1])))
        else:
            self.assertEqual(action, 'wait')

    def run_batch(self):
        batch = dict(commit=SHA, applications={}, suspended_operator=self.items)
        with patch.object(cd.subprocess, 'run'), patch.object(cd.policy_checks, 'enforce'):
            cd.apply('candidate', self.root, SHA, batch)

    def test_profile_gates(self):
        for profile, enabled in [('spark', True), ('operator', False), ('operator', True)]:
            result = release.build_plan(CANDIDATE, feedback=False, profile=profile, streams=enabled)
            self.assertEqual('suspended_operator' in result, profile == 'operator' and enabled)
            if profile == 'operator':
                self.assertEqual({v['action'] for v in result['applications'].values()}, {'inactive-profile'})

    @unittest.skipUnless(shutil.which('kubectl'), 'offline kustomize unavailable')
    def test_render_each_app(self):
        directory = self.root / 'base'
        shutil.copytree(op.ROOT / 'spark-operator/streaming', directory)
        base = directory / 'Kustomization'
        data = yaml.safe_load(base.read_bytes())
        for app, (_, name) in op.ci.APPS.items():
            data.update(op.source_for(app, IMAGE)['kustomize'])
            base.write_text(yaml.safe_dump(data), encoding='utf8')
            doc, = yaml.safe_load_all(subprocess.check_output(['kubectl', 'kustomize', str(directory)]))
            self.assertEqual(doc['metadata']['name'], name)
            self.assertEqual(doc['spec'], dict(self.live[name]['spec'], image=IMAGE))

    def test_operator_only_queue(self):
        import os
        flags = dict(CD_APPLY_ENABLED='true', CD_SPARK_PROFILE='operator')
        with patch.object(os, 'getenv', side_effect=flags.get), \
                patch.object(cd.subprocess, 'check_output', return_value=json.dumps(
                    dict(commit=SHA, applications={}, suspended_operator=self.items))), \
                patch.object(cd.policy_checks, 'enforce', return_value='ALLOW') as policy, \
                patch.object(cd, 'apply') as run:
            cd.main('candidate')
            policy.assert_called_once()
            self.assertEqual(run.call_args.args[2:], (SHA, dict(commit=SHA, applications={},
                                                               suspended_operator=self.items)))

    def test_recovery_refuses_activation(self):
        app = 'spark-decision'
        record = op.baseline(cd, app, self.items[app])
        self.live['spark-decision-operator']['spec']['suspend'] = False
        with self.assertRaisesRegex(RuntimeError, 'suspended'):
            op.synchronize(cd, app, record, 'owner', SHA, recovering=True)
        self.assertFalse(self.calls)

    def test_extra_rendered_resource_never_syncs(self):
        record = op.baseline(cd, 'spark-delta', self.items['spark-delta'])
        def extra(cmd, kind, action, *args):
            output = self.remote(cmd, kind, action, *args)
            return output + '\n---\nkind: Secret' if action == 'manifests' else output

        with patch.object(cd, 'remote', extra), self.assertRaises(ValueError):
            op.synchronize(cd, 'spark-delta', record, 'owner', SHA)
        self.assertFalse(self.calls)

    def test_old_driver_pod_blocks_update(self):
        with patch.object(cd, 'get', side_effect=[
                self.live['delta-loader-operator'],
                {'items': [dict(metadata=dict(name='delta-loader-operator-driver'),
                                status=dict(phase='Running'))]}]), self.assertRaisesRegex(RuntimeError, 'pod'):
            op.idle(cd, 'spark-delta')

    def legacy(self, app='spark', *, pods=(), replicas=1, missing=False):
        def read(kind, *args):
            if kind == 'pods':
                return {'items': list(pods)}
            if kind == 'deployment':
                self.assertEqual(args[0], 'delta-loader' if app == 'delta' else 'spark-decision')
                return dict(metadata={}, spec=dict(replicas=replicas))
            self.assertEqual(kind, 'sparkapplications.sparkoperator.k8s.io')
            return {'items': [] if missing else list(self.live.values())}
        with patch.object(cd, 'get', side_effect=read):
            op.legacy_guard(cd, app)

    def test_profiles_and_independent_cutover(self):
        self.live['spark-decision-operator']['spec']['suspend'] = False
        for app in ('spark', 'spark-nov-full'):
            with self.assertRaisesRegex(RuntimeError, 'suspended'):
                self.legacy(app)
        self.legacy('delta')
        self.legacy(missing=True)
        with self.assertRaisesRegex(RuntimeError, 'disabled'):
            self.legacy(missing=True, replicas=0)

    def test_orphan_after_operator_removal(self):
        for meta in [dict(name='spark-decision-operator-driver'),
                     dict(name='executor', labels={op.GROUP + '/app-name': 'spark-decision-operator'}),
                     dict(name='driver', ownerReferences=[dict(kind=op.KIND, name='spark-decision-operator')])]:
            pod = dict(metadata=meta, status=dict(phase='Pending'))
            with self.assertRaisesRegex(RuntimeError, 'pod'):
                self.legacy(missing=True, pods=[pod])
            pod['status']['phase'] = 'Succeeded'
            self.legacy(missing=True, pods=[pod])

    def test_operator_transition(self):
        live = self.live['delta-loader-operator']
        for state in ('SUBMITTED', 'RUNNING', 'PENDING_RERUN', 'UNKNOWN'):
            live['status'] = dict(applicationState=dict(state=state))
            with self.assertRaisesRegex(RuntimeError, 'suspended'):
                self.legacy('delta')
        live['status'] = dict(executorState={'executor': 'RUNNING'})
        with self.assertRaisesRegex(RuntimeError, 'suspended'):
            self.legacy('delta')
        live['status'] = {}
        live['metadata']['deletionTimestamp'] = 'now'
        with self.assertRaisesRegex(RuntimeError, 'suspended'):
            self.legacy('delta')

    def test_missing_access_blocks_only_legacy_spark(self):
        with patch.object(cd, 'get', side_effect=RuntimeError('forbidden')) as read:
            for app in ('redis-consumer', 'feedback-bronze-1216', 'frontend'):
                op.legacy_guard(cd, app)
            read.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'forbidden'):
                op.legacy_guard(cd, 'delta')

    def test_guard_rechecked_before_sync(self):
        (self.root / 'stream-plan').write_text(json.dumps(dict(
            applications={'spark': dict(action='guarded', images={})})))
        (self.root / 'spark.json').write_text('{"state": {"configmaps": {}}}')
        with patch.object(cd.policy_checks, 'enforce'), \
                patch.object(op, 'legacy_guard', side_effect=[None, RuntimeError('cutover')]) as guard:
            cd.hook(self.root, 'start', 'spark', self.root)
            with self.assertRaisesRegex(RuntimeError, 'cutover'):
                cd.hook(self.root, 'pre-sync', 'spark', self.root)
            self.assertEqual(guard.call_count, 2)

    def test_approved_recovery_cannot_restart_legacy(self):
        approved = json.dumps({'delta': [SHA, 'c'*40]})
        with patch.object(cd.os, 'environ', {'CD_RECOVERY_PAIRS': approved}), \
                patch.object(op, 'legacy_guard', side_effect=RuntimeError('cutover')), \
                patch.object(cd, 'remote') as remote, self.assertRaisesRegex(RuntimeError, 'cutover'):
            cd.restore('delta', {'revision': 'c'*40}, 'owner', self.root, SHA)
        remote.assert_not_called()

    def test_success(self):
        self.run_batch()
        self.assertEqual(self.calls, [(app, SHA) for app in self.items])
        for obj in self.live.values():
            self.assertTrue(obj['spec']['suspend'])
            self.assertEqual(obj['spec']['image'], IMAGE)

    def test_active_blocks_entire_pair(self):
        self.live['delta-loader-operator']['status'] = dict(applicationState=dict(state='RUNNING'))
        with self.assertRaisesRegex(RuntimeError, 'suspended'):
            self.run_batch()
        self.assertFalse(self.calls)

    def test_partial_recovery(self):
        self.fail.add(('spark-delta', SHA))
        before = deepcopy(self.live)
        with self.assertRaisesRegex(RuntimeError, 'sync failure'):
            self.run_batch()
        self.assertEqual(self.live, before)
        self.assertEqual(self.calls[-2:], [('spark-delta', 'c'*40), ('spark-decision', 'c'*40)])
        self.lock.assert_called_with(('airflow', 'pipeline', 'redis'), self.root.name, '')

    def test_failed_recovery_keeps_lock(self):
        self.fail.update([('spark-delta', SHA), ('spark-decision', 'c'*40)])
        with self.assertRaises(RuntimeError):
            self.run_batch()
        self.lock.assert_called_once_with(('airflow', 'pipeline', 'redis'), '', self.root.name)

    def test_changed_checkpoint_blocks_restore(self):
        app = 'spark-delta'
        record = op.baseline(cd, app, self.items[app])
        self.live['delta-loader-operator']['spec']['arguments'].append('--changed')
        with self.assertRaisesRegex(RuntimeError, 'drift'):
            op.synchronize(cd, app, record, 'owner', SHA, recovering=True)
        self.assertFalse(self.calls)
