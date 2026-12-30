"""Use only in-memory Kubernetes objects and Argo deployment history."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch

import yaml

from test_release import ARGO, SHA, release
import configmap_recovery as recovery


OLD = 'a' * 40
BASE = 'b' * 40
NAME = 'backend-runtime-g2m7tkc9h5'


class Recovery(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CD_APPLY_ENABLED='true', CD_GITOPS_ENABLED='false',
                                     CD_DISCORD_APPROVAL_ENABLED='true'))
        self.approved = self.enterContext(patch.object(recovery.policy_checks, 'approved', return_value=True))
        self.cd = Mock()
        self.cd.get.side_effect = self.get
        self.cd.kube.side_effect = self.kube
        self.cd.remote.side_effect = self.remote
        self.authorize = Mock()
        self.plan = dict(commit=SHA, gitops_revision=BASE, applications={'backend': dict(action='sync', images={})})
        self.folder = Path('test-owner')
        self.maps = {}
        self.created = []
        self.spec = {'containers': [dict(name='fastapi', envFrom=[{'configMapRef': {'name': NAME}}])]}
        self.dep = dict(kind='Deployment', metadata=dict(name='backend', uid='dep'),
                        spec=dict(selector={'matchLabels': {'app': 'backend'}}, template=dict(spec=self.spec)))
        self.rs = dict(metadata=dict(name='rs', ownerReferences=[dict(controller=True, kind='Deployment', uid='dep')]),
                       spec=dict(replicas=1, template=dict(spec=self.spec)), status=dict(replicas=1))
        self.original = dict(apiVersion='v1', kind='ConfigMap',
                             metadata=dict(name=NAME, uid='old', annotations={'argocd.argoproj.io/hook': 'Sync'}),
                             data={'FLAG': 'fixture-private'})
        self.docs = {OLD: [copy.deepcopy(self.dep), self.original], BASE: []}
        self.app = yaml.safe_load(release.application_file('backend').read_bytes())
        self.application(SHA)

    def application(self, revision):
        self.app['metadata']['uid'] = 'app'
        self.app['status'] = dict(sync=dict(status='OutOfSync', revision=revision),
                                  history=[dict(revision=r, source=copy.deepcopy(self.app['spec']['source']))
                                           for r in (OLD, BASE)])

    def get(self, *args):
        if args == ('deployment', 'backend'):
            return self.dep
        resource, flag, selector = args
        self.assertEqual((flag, selector), ('-l', 'app=backend'))
        return dict(items={'replicasets': [self.rs], 'pods': []}[resource])

    def kube(self, *args, body=None):
        if args[0] == 'create':
            self.assertEqual(args, ('create', '-f', '-', '-o', 'name'))
            obj = json.loads(body)
            name = obj['metadata']['name']
            self.assertNotIn(name, self.maps)
            self.created.append(name)
            self.maps[name] = obj
            return 'configmap/' + name
        self.assertEqual(args[:2], ('get', 'configmap'))
        self.assertEqual(args[-3:], ('--ignore-not-found', '-o', 'json'))
        items = [self.maps[n] for n in args[2:-3] if n in self.maps]
        return json.dumps(dict(kind='List', items=items))

    def remote(self, *args):
        if args[0] == 'team5-configmap-recover':
            self.assertTrue(recovery.RESTRICTED.get())
            self.assertEqual(args[4:7], (OLD, self.folder.name, NAME))
            obj = recovery.candidate(self.docs[OLD], NAME, dict(owners={'backend': 'dep'}, keys=set()))
            self.assertEqual(args[-1], recovery.guard.fingerprint(obj)[1])
            self.cd.kube('create', '-f', '-', '-o', 'name', body=json.dumps(obj))
            return 'restored ' + NAME
        if args == ('argocd', 'app', 'get', 'backend', '--refresh', '-o', 'json'):
            return json.dumps(self.app)
        self.assertEqual(args[:-1], ('argocd', 'app', 'manifests', 'backend', '--revision'))
        return yaml.safe_dump_all(self.docs[args[-1]])

    def run_check(self, **kwargs):
        recovery.preflight(self.cd, self.folder, self.plan, **kwargs)

    def test_exact_old_revision_only_once_and_no_payload_in_audit(self):
        self.run_check()
        self.run_check()
        self.assertEqual(self.created, [NAME])
        restored = self.maps[NAME]
        self.assertEqual(restored['data'], self.original['data'])
        self.assertEqual(restored['metadata']['namespace'], 'default')
        self.assertNotIn('uid', restored['metadata'])
        self.assertNotIn('argocd.argoproj.io/hook', restored['metadata']['annotations'])
        self.assertEqual(restored['metadata']['annotations']['argocd.argoproj.io/sync-options'], 'Prune=false')
        log = str(self.cd.audit.call_args_list)
        self.assertIn('configmap-restored', log)
        self.assertIn(OLD, log)
        self.assertNotIn('fixture-private', log)
        self.assertEqual(self.cd.swap.call_count, 2)
        self.cd.swap.assert_called_with(('backend',), self.folder.name, '')

    def partial_plan(self):
        self.app, = [d for d in yaml.safe_load_all((ARGO / 'gitops-main.yaml').read_bytes())
                     if d['metadata']['name'] == 'backend']
        os.environ['CD_GITOPS_ENABLED'] = 'true'
        self.application(BASE)
        self.app['spec']['syncPolicy']['automated']['prune'] = False
        self.plan['applications']['frontend'] = dict(action='sync', images={'frontend': 'held'})
        return copy.deepcopy(self.plan)

    def test_partial_recovery_uses_full_approval_and_skips_held_service(self):
        approved = self.partial_plan()
        self.approved.side_effect = lambda plan: plan == approved
        with patch.object(recovery, 'missing', wraps=recovery.missing) as missing:
            self.run_check(authorize=self.authorize, only=frozenset({'backend'}))
        missing.assert_called_once_with(self.cd, 'backend')
        self.assertEqual(self.created, [NAME])
        self.assertEqual(self.approved.call_count, 2)
        self.assertEqual(self.authorize.call_count, 2)

    def test_partial_approval_expired_under_lock(self):
        self.partial_plan()
        self.approved.side_effect = [True, False]
        with self.assertRaisesRegex(RuntimeError, 'authorization or source changed'):
            self.run_check(authorize=self.authorize, only=frozenset({'backend'}))
        self.assertFalse(self.created)
        self.cd.swap.assert_called_with(('backend',), self.folder.name, '')

    def test_partial_recovery_rejects_unselected_target(self):
        self.partial_plan()
        with self.assertRaisesRegex(RuntimeError, 'invalid ConfigMap recovery scope'):
            self.run_check(authorize=self.authorize, only=frozenset({'cloudflared'}))
        self.cd.swap.assert_not_called()

    def test_gitops_base_and_fresh_authorization(self):
        self.app, = [d for d in yaml.safe_load_all((ARGO / 'gitops-main.yaml').read_bytes())
                     if d['metadata']['name'] == 'backend']
        os.environ['CD_GITOPS_ENABLED'] = 'true'
        self.application(BASE)
        self.app['spec']['syncPolicy']['automated']['prune'] = True
        with self.assertRaisesRegex(RuntimeError, 'unsafe'):
            self.run_check(authorize=self.authorize)
        self.app['spec']['syncPolicy']['automated']['prune'] = False
        self.authorize.reset_mock()
        self.run_check(authorize=self.authorize)
        self.assertEqual(self.authorize.call_count, 2)
        self.assertEqual(self.created, [NAME])

    def test_no_recovery_for_external_unversioned_or_optional_names(self):
        self.spec['containers'][0]['envFrom'] = [
            {'configMapRef': {'name': n}} for n in ('backend-runtime', 'pipeline-config', 'frontend-runtime-1234567890')]
        self.spec['containers'][0]['envFrom'].append({'configMapRef': {'name': NAME, 'optional': True}})
        self.run_check()
        self.cd.kube.assert_not_called()
        self.cd.swap.assert_not_called()

    def test_old_replica_only_and_unknown_history(self):
        self.dep['spec']['template'] = dict(spec={'containers': [dict(name='fastapi')]})
        self.rs['status']['replicas'] = self.rs['spec']['replicas'] = 0
        with patch.dict(self.docs, {OLD: []}):
            self.run_check()
            self.assertFalse(self.created)
            self.assertIn('configmap-no-source', str(self.cd.audit.call_args_list))
        self.run_check()
        self.assertEqual(self.created, [NAME])

    def test_missing_required_source_wrong_namespace_or_unbound_map_blocks(self):
        foreign = copy.deepcopy(self.original)
        foreign['metadata']['namespace'] = 'other'
        for docs in ([], [self.original], [self.dep, foreign], [self.dep, self.original, self.original]):
            with patch.dict(self.docs, {OLD: docs}), self.assertRaises((RuntimeError, ValueError)):
                self.run_check()
        self.assertFalse(self.created)

    def test_foreign_source_operation_and_unapproved_never_write(self):
        with patch.dict(os.environ, CD_APPLY_ENABLED='false'):
            self.run_check()
        with patch.dict(os.environ, CD_DISCORD_APPROVAL_ENABLED='false'):
            self.run_check()
        self.cd.get.assert_not_called()
        self.approved.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'approval'):
            self.run_check()
        self.approved.return_value = True
        with patch.dict(self.app, operation={'sync': True}), self.assertRaises(RuntimeError):
            self.run_check()
        with patch.dict(self.app['spec']['source'], path='apps/other'), self.assertRaises(RuntimeError):
            self.run_check()
        self.cd.swap.assert_not_called()
        with patch.dict(self.app['status']['history'][0]['source'], repoURL='other'), self.assertRaises(RuntimeError):
            self.run_check()
        self.assertFalse(self.created)

    def test_busy_lock_or_changed_approval_stops_before_create(self):
        self.cd.swap.side_effect = recovery.release_lock.Busy()
        with self.assertRaises(recovery.policy_checks.Deferred):
            self.run_check()
        self.cd.swap.side_effect = None
        self.approved.side_effect = [True, False]
        with self.assertRaisesRegex(RuntimeError, 'authorization'):
            self.run_check()
        self.cd.swap.assert_called_with(('backend',), self.folder.name, '')
        self.assertFalse(self.created)

    def test_replaced_workload_or_app_and_lost_lock_block(self):
        def replace(*args):
            self.dep['metadata']['uid'] = 'replacement'
            self.rs['metadata']['ownerReferences'][0]['uid'] = 'replacement'

        self.cd.admission.side_effect = replace
        with self.assertRaisesRegex(RuntimeError, 'references changed'):
            self.run_check()
        self.cd.admission.side_effect = lambda *args: self.app['metadata'].update(uid='replacement')
        with self.assertRaisesRegex(RuntimeError, 'source changed'):
            self.run_check()
        self.cd.admission.side_effect = [None, RuntimeError('lock lost')]
        with self.assertRaisesRegex(RuntimeError, 'lock lost'):
            self.run_check()
        self.assertFalse(self.created)

    def test_existing_or_deleting_never_overwritten(self):
        self.maps[NAME] = dict(self.original, data={'FLAG': 'different'})
        self.run_check()
        self.cd.swap.assert_not_called()
        self.maps[NAME]['metadata']['deletionTimestamp'] = 'now'
        with self.assertRaisesRegex(RuntimeError, 'deletion in progress'):
            self.run_check()
        self.assertFalse(self.created)

    def test_concurrent_restore_during_lock_must_match_history(self):
        def concurrent(*args):
            self.maps.setdefault(NAME, copy.deepcopy(self.original))

        self.cd.admission.side_effect = concurrent
        self.run_check()
        self.assertIn('configmap-already-present', str(self.cd.audit.call_args_list))
        self.maps.clear()
        self.cd.admission.side_effect = lambda *args: self.maps.update(
            {NAME: dict(self.original, data={'FLAG': 'changed'})})
        with self.assertRaisesRegex(RuntimeError, 'conflict'):
            self.run_check()
        self.assertFalse(self.created)
        self.assertEqual(self.maps[NAME]['data']['FLAG'], 'changed')

    def test_racing_create_and_failed_verification(self):
        self.maps[NAME] = dict(self.original, data={'FLAG': 'changed'})
        with self.assertRaisesRegex(RuntimeError, 'conflict'):
            recovery.restore(self.cd, 'backend', OLD, self.original, plan=self.plan,
                             owner=self.folder.name, gitops=False)
        self.assertFalse(self.created)
        self.maps.clear()

        def corrupt(*args, **kwargs):
            result = self.kube(*args, **kwargs)
            if args[0] == 'create':
                self.maps[NAME]['data']['FLAG'] = 'corrupt'
            return result

        self.cd.kube.side_effect = corrupt
        with self.assertRaisesRegex(RuntimeError, 'verification failed'):
            self.run_check()
        self.assertNotIn('configmap-restored', str(self.cd.audit.call_args_list))
        self.cd.swap.assert_called_with(('backend',), self.folder.name, '')

    @unittest.skipUnless(shutil.which('kubectl'), 'requires local kubectl kustomize')
    def test_actual_generated_maps_and_binary_selection(self):
        for app in ('frontend', 'backend', 'cloudflared', 'redis-consumer'):
            docs = list(yaml.safe_load_all(subprocess.check_output(
                ['kubectl', 'kustomize', str(release.K8S / app)])))
            for dep in (d for d in docs if d['kind'] == 'Deployment'):
                self.assert_generated_maps(app, docs, dep)

    def assert_generated_maps(self, app, docs, dep):
        required = {}
        recovery.guard.collect(dep['spec']['template']['spec'], required, {})
        for name, keys in required.items():
            if not recovery.eligible(app, name):
                continue
            req = dict(owners={dep['metadata']['name']: 'uid'}, keys=keys)
            result = recovery.candidate(docs, name, req)
            self.assertEqual(result['metadata']['name'], name)
            if 'binaryData' in result:
                cm, = [d for d in docs if d['metadata']['name'] == name]
                cm['binaryData']['serving-selection.json'] = 'e30='
                with self.assertRaisesRegex(ValueError, 'hash'):
                    recovery.candidate(docs, name, req)
