"""Local Git objects and fake Argo/lock clients only. No remote transport."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch, Mock

import yaml

from test_release import SHA, receipt, release
import gitops_main as main
import rollout as cd


class GitOpsMain(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.folder / 'repo'
        self.repo.mkdir()
        self.plan = release.preview(release.build_plan(receipt('mlflow'), feedback=False))
        self.apps = self.plan['applications']
        self.path = self.repo/'apps/mlflow'
        self.path.mkdir(parents=True)
        for name in ('components.yaml', 'kustomization.yaml'):
            (self.path/name).write_bytes((release.K8S/'mlflow'/name).read_bytes())

    def test_git_commit_is_idempotent(self):
        main.git(self.repo, 'init', '-b', 'main')
        main.git(self.repo, 'add', '.')
        main.git(self.repo, '-c', 'user.name=test', '-c', 'user.email=test@example.invalid',
                 'commit', '-m', 'baseline')
        old = main.git(self.repo, 'rev-parse', 'HEAD')
        new = main.commit(self.repo, self.apps, SHA)
        self.assertNotEqual(old, new)
        self.assertEqual(new, main.commit(self.repo, self.apps, SHA))
        self.assertEqual(main.git(self.repo, 'diff', '--name-only', old, new), 'apps/mlflow/components.yaml')

    def test_unauthorized_or_stale(self):
        with patch.object(os, 'environ', {'CD_GITOPS_ENABLED': 'true', 'CD_MANAGE_PENDING': 'true',
                                     'CD_DISCORD_APPROVAL_ENABLED': 'true', 'CD_APPLY_ENABLED': 'true',
                                     'CD_RECHECK_ENABLED': 'true'}), patch.object(main, 'git') as git:
            with patch.object(main.discord_approval, 'verify', side_effect=ValueError):
                with self.assertRaises(ValueError):
                    main.prepare(cd, self.folder, self.plan, 'fake')
            with patch.object(main.discord_approval, 'verify'), patch.object(
                    main.discord_approval, 'load_request', return_value=(self.plan, {})), patch.object(
                    main.pending_cd, 'dev', return_value=SHA), patch.object(
                    main.pending_cd, 'verify', side_effect=ValueError):
                with self.assertRaises(ValueError):
                    main.prepare(cd, self.folder, self.plan, 'fake')
            git.assert_not_called()

    def test_advanced_dev_defers_before_gitops_access(self):
        flags = {k: 'true' for k in ('CD_GITOPS_ENABLED', 'CD_MANAGE_PENDING', 'CD_APPLY_ENABLED',
                                      'CD_RECHECK_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED')}
        with patch.object(os, 'environ', flags), patch.object(main.discord_approval, 'verify'), patch.object(
                main.discord_approval, 'load_request', return_value=(self.plan, {})), patch.object(
                main.pending_cd, 'dev', return_value='a'*40), patch.object(main.pending_cd, 'verify',
                side_effect=ValueError), patch.object(main, 'git') as git:
            with self.assertRaises(main.policy_checks.Deferred):
                main.prepare(cd, self.folder, self.plan, 'fake')
            git.assert_not_called()

    def test_template_and_sidecars(self):
        plan = release.preview(release.build_plan(receipt('frontend', 'day-close'), feedback=False))
        for name in plan['applications']:
            shutil.copytree(release.K8S/name, self.repo/'apps'/name)
        path = self.repo/'apps/day-close/kustomization.yaml'
        path.write_bytes(path.read_bytes().replace(b'job.yaml=job.yaml', b'job.yaml=job.yaml.txt'))
        main.update(self.repo, plan['applications'])
        web = self.repo/'apps/frontend/deployment.yaml'
        pod = yaml.safe_load(web.read_bytes())['spec']['template']['spec']
        images = {c['name']: c['image'] for c in cd.containers(pod)}
        self.assertEqual(images['copy-static'], images['django'])
        self.assertIn('web-sha-' + SHA[:7], images['django'])
        self.assertTrue(images['nginx'].startswith('nginx:'))
        self.assertIn('daily-batch-sha-' + SHA[:7], path.read_text(encoding='utf8'))

    def test_live_app_requires_exact_gitops_source(self):
        fake = Mock()
        app = next(d for d in yaml.safe_load_all((cd.HERE/'gitops-main.yaml').read_bytes())
                   if d['metadata']['name'] == 'mlflow')
        app['status'] = {'health': {'status': 'Healthy'}, 'sync': {'status': 'Synced', 'revision': SHA}}
        fake.remote.return_value = json.dumps(app)
        main.check_app(fake, 'mlflow', SHA)
        with self.assertRaises(main.policy_checks.Deferred):
            main.check_app(fake, 'mlflow', '0'*40)
        app['spec']['source']['kustomize'] = {'images': ['old']}
        fake.remote.return_value = json.dumps(app)
        with self.assertRaises(RuntimeError):
            main.check_app(fake, 'mlflow', SHA)

    def attempt(self, *, moved=False, failed=False, busy=False, wait=False):
        self.calls = []
        def fake_git(repo, *args, **kwargs):
            self.calls.append(args[0])
            if args[0] == 'ls-remote':
                return ('f'*40 if moved else 'a'*40) + ' refs/heads/main'
            self.assertEqual(args, ('push', 'origin', 'HEAD:refs/heads/main'))

        def check(client, name, rev, wait=False):
            if wait:
                self.assertEqual(rev, 'b'*40)
                if failed:
                    raise RuntimeError('unhealthy')

        self.swap = self.enterContext(patch.object(cd, 'swap', side_effect=cd.release_lock.Busy() if busy else None))
        self.audit = self.enterContext(patch.object(cd, 'audit'))
        self.enterContext(patch.object(cd, 'admission'))
        self.enterContext(patch.object(cd, 'verify', return_value={'mlflow': self.apps['mlflow']['images']}))
        self.enterContext(patch.object(main, 'git', side_effect=fake_git))
        self.enterContext(patch.object(main, 'authorize'))
        self.enterContext(patch.object(main, 'check_app', side_effect=check))
        self.enterContext(patch.object(main.policy_checks, 'enforce', return_value='ALLOW',
                                       side_effect=main.policy_checks.Deferred('busy') if wait else None))
        def locked():
            main.publish(cd, self.folder, self.repo, 'fake', self.apps, self.plan,
                         dict(self.plan, commit='a'*40), 'b'*40)

        cd.apply(None, self.folder, SHA, self.plan, gitops=locked)

    def test_lock_busy(self):
        with self.assertRaises(main.policy_checks.Deferred):
            self.attempt(busy=True)
        self.assertEqual(self.calls, [])

    def test_wait_under_lock(self):
        with self.assertRaises(main.policy_checks.Deferred):
            self.attempt(wait=True)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.swap.call_count, 2)

    def test_main_advanced(self):
        with self.assertRaises(main.policy_checks.Deferred):
            self.attempt(moved=True)
        self.assertEqual(self.calls, ['ls-remote'])
        self.assertEqual(self.swap.call_count, 2)

    def test_failed_sync_retains_lock(self):
        with self.assertRaisesRegex(RuntimeError, 'requires review'):
            self.attempt(failed=True)
        self.assertEqual(self.swap.call_count, 1)
        self.assertNotIn('verified', [c.args[1] for c in self.audit.call_args_list])

    def test_confirmed(self):
        self.attempt()
        self.assertEqual(self.calls, ['ls-remote', 'push'])
        self.assertEqual(self.swap.call_count, 2)
        events = [c.args[1] for c in self.audit.call_args_list]
        self.assertLess(events.index('gitops-published'), events.index('verified'))
