"""Forced SSH recovery protocol, using no SSH or Kubernetes endpoint."""
import json
import os
import shlex
import subprocess
import unittest
from unittest.mock import Mock, patch

import yaml

import test_configmap_recovery as fixture
import recovery_ssh as ssh
import rollout


class Restricted(unittest.TestCase):
    def setUp(self):
        self.case = fixture.Recovery()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.owner = '1' * 32
        self.cm = dict(metadata=dict(uid='lock'), data=dict.fromkeys(ssh.lock.SLOTS, ''))
        self.cm['data'].update(owner=ssh.lock.SCHEMA, backend=self.owner)
        self.server = Mock()
        self.server.get.side_effect = self.get
        self.server.remote.side_effect = self.case.remote
        self.server.kube.side_effect = self.case.kube
        self.request = ['team5-configmap-recover', 'backend', 'dev', fixture.SHA, fixture.OLD,
                        self.owner, fixture.NAME, ssh.guard.fingerprint(self.case.original)[1]]

    def get(self, *args):
        if args == ('configmap', ssh.lock.NAME):
            return self.cm
        return self.case.get(*args)

    def send(self, *args):
        return ssh.dispatch(self.server, shlex.join(args))

    def test_real_client_through_forced_command_twice(self):
        self.cm['data']['backend'] = ''
        self.case.spec['containers'][0]['env'] = [dict(name='PRIVATE', value='never-forward')]
        def kube(*args, body=None):
            if args[0] == 'patch':
                ops = json.loads(args[-1])
                self.cm['data']['backend'] = ops[-1]['value']
                return ''
            if args[:3] == ('get', 'configmap', ssh.lock.NAME):
                return json.dumps(self.cm)
            return self.case.kube(*args, body=body)

        def remote(*args):
            if args[2] == 'get':
                return json.dumps(self.case.app)
            return self.case.remote(*args)

        def transport(cmd, **opts):
            self.assertEqual(cmd[-2], 'team5-recovery@192.168.0.228')
            self.assertEqual(opts['input'], '')
            reply = ssh.dispatch(self.server,cmd[-1])
            self.assertNotIn('never-forward', reply)
            return subprocess.CompletedProcess(cmd, 0, reply, '')

        self.server.kube.side_effect = kube
        self.server.remote.side_effect = remote
        env = dict(ARGO_SSH_KEY='fixture', ARGO_SSH_HOST_KEYS='hosts')
        with patch.dict(os.environ, env), patch.object(subprocess, 'run', transport), patch.object(rollout,'audit'):
            for _ in range(2):
                ssh.recovery.preflight(rollout, self.case.folder.parent/self.owner, self.case.plan)
        self.assertEqual(self.case.created, [fixture.NAME])
        self.assertEqual(self.cm['data']['backend'], '')
        self.assertFalse(ssh.recovery.RESTRICTED.get())

    def test_restore_from_history_only(self):
        receipt = self.send(*self.request)
        self.assertEqual(receipt, 'restored ' + fixture.NAME)
        self.assertEqual(self.case.created, [fixture.NAME])
        with self.assertRaises(KeyError):
            self.send(*self.request)
        self.assertEqual(self.case.created, [fixture.NAME])

    def test_reject_wrong_source_owner_and_digest(self):
        for index, value in enumerate(['other', 'redis-consumer', 'other', 'f'*40,
                                       'c'*40, '3'*32, 'team5-release-lock', '0'*64]):
            bad = self.request.copy()
            bad[index] = value
            with self.assertRaises((ValueError, RuntimeError)):
                self.send(*bad)
        self.assertFalse(self.case.created)

    def test_no_generic_command_or_untrusted_input(self):
        for cmd in ('kubectl -n default create -f - -o name', 'kubectl -n default get secrets -o json',
                    'kubectl -n default get configmap other --ignore-not-found -o json',
                    'kubectl -n other get deployment frontend -o json',
                    'kubectl -n default get pods -l app=other -o json',
                    'kubectl -n default get deployment frontend -o json && id',
                    'argocd app sync backend', 'argocd app get backend --refresh -o json extra',
                    'argocd app manifests backend --revision dev', 'sh -c id'):
            with self.assertRaises(ValueError):
                ssh.dispatch(self.server, cmd)
        self.assertEqual(self.server.mock_calls, [])

    def test_lock_patch_exact_and_scoped(self):
        prefix = ['kubectl','-n','default','patch','configmap',ssh.lock.NAME,'--type=json','-p']
        self.server.kube.side_effect = None
        for slot in ('redis', 'airflow', 'backend'):
            ops = ssh.lock.change_owners(self.cm, (slot,), self.cm['data'][slot],
                                         '' if slot == 'backend' else self.owner)
            if slot == 'backend':
                ops[-1]['path'] = '/data/redis'
            with self.assertRaises(ValueError):
                self.send(*prefix, json.dumps(ops))
        self.server.kube.assert_not_called()
        ops = ssh.lock.change_owners(self.cm, ('backend',), self.owner, '')
        self.assertEqual(self.send(*prefix, json.dumps(ops)), 'released')
        self.server.kube.assert_called_once()

    def test_only_recovery_uses_restricted_login(self):
        env = dict(ARGO_SSH_USER='deploy', ARGO_SSH_KEY='fixture', ARGO_SSH_HOST_KEYS='hosts')
        with patch.dict(os.environ, env), patch.object(subprocess, 'run', return_value=Mock(returncode=0)) as run:
            def fail(*args):
                rollout.remote('test')
                raise RuntimeError('offline')
            self.case.cd.get.side_effect = fail
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                self.case.run_check()
            self.assertIn('team5-recovery@192.168.0.228', run.call_args.args[0])
            rollout.remote('test')
            self.assertIn('deploy@192.168.0.228', run.call_args.args[0])

    def test_rbac_scope_and_admission_binding(self):
        sa, role, policy, binding, grant = yaml.safe_load_all((fixture.ARGO/'recovery-access.yaml').read_bytes())
        self.assertFalse(sa['automountServiceAccountToken'])
        self.assertEqual(grant['subjects'], [dict(kind='ServiceAccount', **sa['metadata'])])
        self.assertEqual(grant['roleRef']['name'], role['metadata']['name'])
        self.assertEqual(grant['metadata']['namespace'], 'default')
        self.assertEqual(role['metadata']['namespace'], 'default')
        self.assertEqual([(r['resources'],r['verbs']) for r in role['rules']], [
            (['configmaps'],['get','create']), (['configmaps'],['patch']), (['deployments'],['get']),
            (['replicasets'],['list']), (['pods'],['list'])])
        self.assertEqual(role['rules'][1]['resourceNames'], [ssh.lock.NAME])
        self.assertEqual(role['rules'][2]['resourceNames'], list(ssh.APPS))
        self.assertEqual(policy['spec']['failurePolicy'], 'Fail')
        self.assertEqual(binding['spec'], dict(policyName=policy['metadata']['name'], validationActions=['Deny']))
        self.assertIn('system:serviceaccount:ci-cd:team5-cm-recovery',
                      policy['spec']['matchConditions'][0]['expression'])
