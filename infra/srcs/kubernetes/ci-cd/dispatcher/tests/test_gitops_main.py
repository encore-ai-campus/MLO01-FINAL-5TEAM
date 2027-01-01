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
    def test_executor_binding_by_name(self):
        for service in ('spark-nov-full', 'delta'):
            _, variable = release.EXECUTOR[service]
            (target, ops), = release.updates(service, 'next')
            binding = dict(name=variable, value='old')
            fields = [dict(name='POD_NAMESPACE'), dict(name='POD_NAME')]
            driver = dict(name='driver', image='old')
            doc = dict(spec=dict(template=dict(spec=dict(containers=[driver]))))
            for index in (0, 2):
                driver['env'] = fields.copy()
                driver['env'].insert(index, binding)
                actual = main.executor_ops(doc, service, ops)
                self.assertTrue(actual[-1]['path'].endswith(f'/env/{index}/value'))
                self.assertEqual(actual[-2]['value'], variable)
            for invalid in ([], [binding, binding], [dict(binding, value='other')]):
                driver['env'] = invalid
                with self.assertRaises(RuntimeError):
                    main.executor_ops(doc, service, ops)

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

    def test_approval_uses_dev_plan_while_probes_render_gitops(self):
        policy = main.policy_checks
        plan = dict(self.plan, gitops_revision='b' * 40)
        probes = {name: policy.policy.RULES[name] for name in ('frontend', 'cloudflared')}
        client = Mock()
        with patch.object(policy, 'lock_activity'), patch.object(policy, 'web') as web, \
                patch.object(policy, 'tunnel_safe', return_value=True) as tunnel, \
                patch.object(policy, 'approved', return_value=True) as approved:
            facts = policy.observe(client, plan, probes)
        self.assertTrue(facts['cloudflared']['approved'])
        approved.assert_called_once_with(plan)
        self.assertEqual(plan['commit'], SHA)
        web.assert_called_once_with(client, 'frontend', plan['gitops_revision'])
        tunnel.assert_called_once_with(client, plan['gitops_revision'])

    def test_replay_launcher_checks_do_not_block_image_plan(self):
        from test_release import ci, detect_changes

        mapping = self.repo / 'migration/ownership/sources.yaml'
        mapping.parent.mkdir(parents=True)
        sources = {doc['metadata']['name']: doc['spec']['source']['path']
                   for doc in yaml.safe_load_all((release.HERE / 'gitops-main.yaml').read_bytes())}
        for path in sources.values():
            (self.repo / path).mkdir(parents=True, exist_ok=True)
            (self.repo / path / 'kustomization.yaml').write_bytes(b'resources: []')
        mapping.write_text(yaml.safe_dump({'applications': sources}), encoding='utf8')
        main.git(self.repo, 'init', '-b', 'main')
        main.git(self.repo, 'add', '.')
        main.git(self.repo, '-c', 'user.name=test', '-c', 'user.email=test@example.invalid',
                 'commit', '-m', 'fixture')
        revision = main.git(self.repo, 'rev-parse', 'HEAD')
        main.git(self.repo, 'remote', 'add', 'origin', main.URL)
        main.git(self.repo, 'update-ref', 'refs/remotes/origin/main', revision)

        launcher = 'infra/srcs/kubernetes/replay/start.py'
        rules = detect_changes.load_rules()
        plan = detect_changes.plan([launcher, 'web/store/cart.py'], rules)
        tags = {'frontend': f'{ci.REPO}:web-sha-{SHA[:7]}'}
        plan.update(head=SHA, base=revision, tags=tags)
        ci.gitops_plan(plan, self.repo)
        self.assertIn('replay-policy', plan['ci']['checks'])
        self.assertEqual(plan['gitops_manual_review'], [])
        result = ci.candidate(plan, {'frontend': 'sha256:' + 'b' * 64}, True)
        self.assertEqual(result['manifests'], [])
        self.assertEqual(set(result['images']), {'web'})
        self.assertNotIn('replay', result['images']['web']['targets'])

        for path in ('replay/kustomization.yaml', 'replay/another_launcher.py'):
            with self.subTest(path=path):
                mixed = detect_changes.plan([launcher, 'web/store/cart.py',
                                             'infra/srcs/kubernetes/' + path], rules)
                mixed.update(head=SHA, base=revision, tags=tags)
                with self.assertRaisesRegex(ValueError, 'Separate .*: replay'):
                    ci.gitops_plan(mixed, self.repo)

    def init_dag_repository(self):
        mapping = self.repo/'migration/ownership/sources.yaml'
        mapping.parent.mkdir(parents=True)
        sources = {doc['metadata']['name']: doc['spec']['source']['path']
                   for doc in yaml.safe_load_all((release.HERE/'gitops-main.yaml').read_bytes())}
        for path in sources.values():
            (self.repo / path).mkdir(parents=True, exist_ok=True)
            (self.repo / path / 'kustomization.yaml').write_bytes(b'resources: []')
        mapping.write_bytes(yaml.safe_dump(dict(applications=sources)).encode())
        git = lambda *args: main.git(self.repo, *args)
        git('init', '-b', 'main')
        git('add', '.')
        git('-c', 'user.name=test', '-c', 'user.email=test@example.invalid', 'commit', '-m', 'base')
        base = git('rev-parse', 'HEAD')
        git('remote', 'add', 'origin', main.URL)
        git('update-ref', 'refs/remotes/origin/main', base)
        return base, git

    def test_dag_only(self):
        policy = main.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'airflow'}))
        from test_release import ci
        import dag_bundle
        dest = self.repo/'apps/airflow/dags'
        dest.mkdir(parents=True)
        (dest.parent/'kustomization.yaml').write_bytes(b'resources: []')
        for name in dag_bundle.NAMES:
            (dest/name).write_bytes(b'# old')
        extra = dest/'common_model_retraining_283_1218.py'
        extra.write_bytes(b'# retained')
        base, git = self.init_dag_repository()
        for name in dag_bundle.NAMES:
            from test_release import detect_changes
            plan = detect_changes.plan(['infra/srcs/kubernetes/airflow/dags/' + name], detect_changes.load_rules())
            self.assertEqual(plan['ci']['builds'], {})
            plan.update(head=SHA, base='b'*40, tags={})
            ci.gitops_plan(plan, self.repo)
            self.assertEqual(plan['ci']['checks'], ['airflow'])
            candidate = ci.candidate(plan, {}, True)
            self.assertEqual(candidate['manifests'], ['airflow'])
            self.assertEqual(candidate['images'], {})
        carry = dict(images={}, manifests=['airflow'])
        retry = detect_changes.plan([], detect_changes.load_rules(), carry=carry)
        retry.update(head=SHA, base='c'*40, tags={})
        ci.gitops_plan(retry, self.repo, carry)
        self.assertEqual(ci.candidate(retry, {}, True)['dags'], candidate['dags'])
        with patch.object(os, 'environ', dict(os.environ, CD_GITOPS_ENABLED='true')):
            apps = release.preview(release.build_plan(candidate, feedback=False))['applications']
            with self.assertRaises(ValueError):
                release.build_plan(dict(candidate, dags={extra.name: '0'*64}), feedback=False)
        plan = dict(applications=apps, commit=SHA, gitops_revision=base)
        events = [dict(event='candidate', revision=SHA), dict(event='verified', app='airflow', state={})]
        self.assertEqual(main.pending_cd.success.deployed(candidate, plan, events), {})
        with patch.object(main, 'authorize'), patch.object(main.pending_cd, 'read', return_value=candidate), \
                patch.object(main, 'git', side_effect=RuntimeError('clone reached')):
            with self.assertRaisesRegex(RuntimeError, 'clone reached'):
                main.prepare(Mock(), self.folder, plan, 'fake')
        revision = main.commit(self.repo, apps, SHA)
        self.assertEqual(set(git('diff', '--name-only', base, revision).splitlines()),
                         {'apps/airflow/dags/' + n for n in dag_bundle.NAMES})
        self.assertEqual(extra.read_bytes(), b'# retained')
        self.assertEqual(dag_bundle.hashes(dest), candidate['dags'])
        restored = main.revert_commit(self.repo, base, revision)
        self.assertEqual(git('diff', '--name-only', base, restored), '')
        with self.assertRaises(ValueError):
            dag_bundle.promote(release.K8S/'airflow/dags', dest, {extra.name: '0'*64})

    def test_dag_projection(self):
        fake = Mock()
        expected = {'test': 'a'*64}
        fake.kube.side_effect = ['{}', json.dumps(expected), json.dumps(expected)]
        with patch.object(main.time, 'sleep'):
            main.check_dags(fake, expected)
        self.assertEqual(fake.kube.call_count, 3)
        fake.kube.side_effect = None
        fake.kube.return_value = '{}'
        with patch.object(main.time, 'sleep'), self.assertRaisesRegex(RuntimeError, 'projection'):
            main.check_dags(fake, expected)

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
            with patch.object(main.discord_approval, 'verify', return_value=self.plan), patch.object(
                    main.pending_cd, 'dev', return_value=SHA), patch.object(
                    main.pending_cd, 'verify', side_effect=ValueError):
                with self.assertRaises(ValueError):
                    main.prepare(cd, self.folder, self.plan, 'fake')
            git.assert_not_called()

    def test_advanced_dev_defers_before_gitops_access(self):
        flags = {k: 'true' for k in ('CD_GITOPS_ENABLED', 'CD_MANAGE_PENDING', 'CD_APPLY_ENABLED',
                                      'CD_RECHECK_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED')}
        with patch.object(os, 'environ', flags), patch.object(
                main.discord_approval, 'verify', return_value=self.plan), patch.object(
                main.pending_cd, 'dev', return_value='a'*40), patch.object(main.pending_cd, 'verify',
                side_effect=ValueError), patch.object(main, 'git') as git:
            with self.assertRaises(main.policy_checks.Deferred):
                main.prepare(cd, self.folder, self.plan, 'fake')
            git.assert_not_called()

    def test_ci_baseline(self):
        policy = main.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'mlflow'}))
        client = Mock()
        candidate = receipt('mlflow')
        with patch.object(os, 'environ', dict(os.environ, CD_GITOPS_ENABLED='true')):
            with self.assertRaisesRegex(ValueError, 'modes differ'):
                release.build_plan(candidate, feedback=False)
            candidate['gitops_revision'] = 'bad'
            with self.assertRaisesRegex(ValueError, 'baseline'):
                release.build_plan(candidate, feedback=False)
            candidate['gitops_revision'] = 'b' * 40
            self.plan = release.preview(release.build_plan(candidate, feedback=False))
            self.assertEqual(self.plan['gitops_revision'], candidate['gitops_revision'])
        with patch.object(os, 'environ', dict(os.environ, CD_GITOPS_ENABLED='false')):
            with self.assertRaisesRegex(ValueError, 'modes differ'):
                release.build_plan(candidate, feedback=False)
        with patch.object(main, 'authorize'), patch.object(main.pending_cd, 'read', return_value=candidate), \
                patch.object(main, 'git', return_value='c'*40) as git, patch.object(main, 'commit') as commit, \
                patch.object(main, 'check_app', side_effect=RuntimeError('app reached')) as check:
            with self.assertRaises(main.policy_checks.Deferred):
                main.prepare(client, self.folder, self.plan, 'fake')
            client.audit.assert_called_once_with('batch', 'gitops-baseline-changed',
                                                 expected='b'*40, actual='c'*40)
            check.assert_not_called()
            commit.assert_not_called()
            client.apply.assert_not_called()
            git.return_value = 'b'*40
            with self.assertRaisesRegex(RuntimeError, 'app reached'):
                main.prepare(client, self.folder, self.plan, 'fake')
            check.assert_called_once_with(client, 'mlflow', 'b'*40)
            git.reset_mock()
            candidate['gitops_revision'] = 'short'
            with self.assertRaisesRegex(RuntimeError, 'invalid CI'):
                main.prepare(client, self.folder, self.plan, 'fake')
            git.assert_not_called()

    def test_partial_prepare_keeps_original_approval_for_recovery(self):
        base = 'b' * 40
        ready = {'backend': dict(action='sync', images={'backend': 'api'})}
        plan = dict(self.plan, gitops_revision=base,
                    applications=dict(ready, frontend=dict(action='sync', images={'frontend': 'web'})))
        candidate = dict(manifests=[], gitops_revision=base)
        with patch.dict(os.environ, CD_MANAGE_PENDING='true'), patch.object(main, 'authorize') as auth, \
                patch.object(main.pending_cd, 'read', return_value=candidate), \
                patch.object(main, 'git', return_value=base), patch.object(main, 'commit', return_value=base), \
                patch.object(main, 'select_ready', return_value=ready), \
                patch.object(main.configmap_recovery, 'preflight') as maps, \
                patch.object(main.policy_checks, 'enforce', return_value='BLOCK') as enforce:
            with self.assertRaisesRegex(RuntimeError, 'policy did not allow'):
                main.prepare(Mock(), self.folder, plan, 'fake')
            self.assertEqual(maps.call_args.args[2], plan)
            self.assertEqual(maps.call_args.kwargs['only'], {'backend'})
            maps.call_args.kwargs['authorize']()
            auth.assert_called_with(plan)
            self.assertEqual(enforce.call_args.args[1]['applications'], ready)

    def test_partial_scope_rejects_changed_content_or_extra_services(self):
        apps = {'backend': {'images': {'backend': 'approved'}}}
        original = dict(commit=SHA, applications=dict(apps, frontend={}), gitops_revision='b'*40)
        plan = dict(original, applications=apps)
        main.require_scope(original, plan, apps)
        for change in (dict(commit='c'*40), dict(gitops_revision='d'*40),
                       dict(applications={'backend': {'images': {'backend': 'changed'}}}),
                       dict(applications=dict(apps, other={}))):
            altered = dict(plan, **change)
            with self.assertRaisesRegex(RuntimeError, 'unapproved service change'):
                main.require_scope(original, altered, altered['applications'])
        with self.assertRaisesRegex(RuntimeError, 'unapproved service change'):
            main.require_scope(original, plan, original['applications'])

    def test_recovery_requires_every_selected_application(self):
        policy = main.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'airflow', 'mlflow'}))
        base = 'b' * 40
        apps = {
            'frontend': dict(action='sync', images={'frontend': 'web'}),
            'mlflow': dict(action='sync', images={'mlflow': 'server'}),
            'airflow': dict(action='sync', images={'airflow-worker-release': 'training'}),
            'delta': dict(action='hold-stream', images={'delta': 'held'}),
        }
        plan = dict(self.plan, applications=apps, gitops_revision=base)
        candidate = dict(manifests=[], gitops_revision=base)
        env = dict(CD_RECOVERY_PAIRS=json.dumps({'mlflow': [SHA, base]}))
        with patch.object(os, 'environ', env), patch.object(main, 'authorize'), \
                patch.object(main.pending_cd, 'read', return_value=candidate), \
                patch.object(main, 'git', return_value=base) as git, patch.object(main, 'check_app'), \
                patch.object(main, 'commit', return_value='c'*40) as commit, \
                patch.object(main.configmap_recovery, 'preflight') as maps, \
                patch.object(main.policy_checks, 'enforce', return_value='ALLOW'), \
                patch.object(main.pending_cd.success, 'require_mount'), \
                patch.object(main.pending_cd, 'begin') as begin, patch.object(cd, 'apply') as apply, \
                patch.object(cd, 'audit') as audit:
            with self.assertRaisesRegex(RuntimeError, 'airflow'):
                main.prepare(cd, self.folder, plan, 'fake')
            self.assertEqual([call.args[1] for call in git.call_args_list], ['clone', 'rev-parse'])
            maps.assert_not_called()
            begin.assert_not_called()
            apply.assert_not_called()
            self.assertEqual(audit.call_args.args[1], 'recovery-blocked')
            env['CD_RECOVERY_PAIRS'] = json.dumps({'mlflow': [SHA, base], 'airflow': [SHA, base]})
            main.prepare(cd, self.folder, plan, 'fake')
            apply.assert_called_once()
            self.assertEqual(set(commit.call_args.args[1]), {'frontend', 'mlflow', 'airflow'})
            env.clear()
            commit.return_value = base
            main.prepare(cd, self.folder, plan, 'fake')
            self.assertEqual(apply.call_count, 2)

    def test_dag_only_promotion_requires_airflow_recovery(self):
        policy = main.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'airflow'}))
        base = 'b'*40
        dags = {name: 'd'*64 for name in main.dag_bundle.NAMES}
        apps = {'airflow': dict(action='sync', images={}, dags=dags)}
        plan = dict(self.plan, applications=apps, gitops_revision=base)
        candidate = dict(manifests=['airflow'], dags=dags, gitops_revision=base)
        with patch.dict(os.environ, clear=True), patch.object(main, 'authorize'), \
                patch.object(main.pending_cd, 'read', return_value=candidate), \
                patch.object(main, 'git', return_value=base), patch.object(main, 'check_app'), \
                patch.object(main, 'commit', return_value='c'*40), patch.object(cd, 'audit'), \
                patch.object(main.configmap_recovery, 'preflight') as maps, \
                self.assertRaisesRegex(RuntimeError, 'airflow'):
            main.prepare(cd, self.folder, plan, 'fake')
        maps.assert_not_called()

    def test_publish_rechecks_compatibility_before_drain(self):
        base = 'b'*40
        plan = dict(self.plan, gitops_revision=base)
        with patch.dict(os.environ, CD_RECOVERY_PAIRS='{}'), \
                patch.object(main, 'capture_baseline', side_effect=AssertionError('too late')) as capture, \
                patch.object(main, 'git') as git, self.assertRaisesRegex(RuntimeError, 'mlflow'):
            main.publish(cd, self.folder, self.repo, 'fake', self.apps, plan, 'c'*40)
        capture.assert_not_called()
        git.assert_not_called()

    def test_configuration_uses_proposal_for_recovery(self):
        base, proposal = 'b'*40, 'c'*40
        plan = dict(self.plan, gitops_revision=base, proposal=proposal, kind='config-release')
        with patch.object(main, 'capture_baseline', side_effect=LookupError('baseline')), \
                patch.dict(os.environ, CD_RECOVERY_PAIRS=json.dumps({'mlflow': [SHA, base]})):
            with self.assertRaisesRegex(RuntimeError, 'mlflow'):
                main.publish(cd, self.folder, self.repo, 'fake', self.apps, plan, 'd'*40)
            os.environ['CD_RECOVERY_PAIRS'] = json.dumps({'mlflow': [proposal, base]})
            with self.assertRaisesRegex(LookupError, 'baseline'):
                main.publish(cd, self.folder, self.repo, 'fake', self.apps, plan, 'd'*40)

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
        app['metadata']['uid'] = 'fixture'
        app['status'] = {'health': {'status': 'Healthy'}, 'sync': {'status': 'Synced', 'revision': SHA}}
        fake.remote.return_value = json.dumps(app)
        main.check_app(fake, 'mlflow', SHA)
        with self.assertRaises(main.policy_checks.Deferred):
            main.check_app(fake, 'mlflow', '0'*40)
        main.check_app(fake, 'mlflow', '0'*40, recovering_from=SHA)
        with self.assertRaisesRegex(RuntimeError, 'unexpected Argo revision'):
            main.check_app(fake, 'mlflow', '0'*40, recovering_from='f'*40)
        fake.remote.return_value = json.dumps(dict(app, operation={'sync': {}}))
        with self.assertRaisesRegex(RuntimeError, 'operation still running'):
            main.check_app(fake, 'mlflow', SHA, recovering_from='0'*40)
        app['spec']['source']['kustomize'] = {'images': ['old']}
        fake.remote.return_value = json.dumps(app)
        with self.assertRaises(RuntimeError):
            main.check_app(fake, 'mlflow', SHA)

    def attempt(self, *, moved=False, failed=False, busy=False, wait=False, noop=False):
        pair = {} if noop else {'mlflow': [SHA, 'a'*40]}
        self.enterContext(patch.dict(os.environ, CD_RECOVERY_PAIRS=json.dumps(pair)))
        self.calls = []
        def fake_git(repo, *args, **kwargs):
            self.calls.append(args[0])
            if args[0] == 'ls-remote':
                return ('f'*40 if moved else ('b' if 'push' in self.calls else 'a')*40) + ' refs/heads/main'
            self.assertEqual(args, ('push', 'origin', 'HEAD:refs/heads/main'))

        def check(client, name, rev, wait=False):
            if wait:
                self.assertEqual(rev, 'b'*40)
                if failed:
                    raise RuntimeError('unhealthy')

        self.swap = self.enterContext(patch.object(cd, 'swap', side_effect=cd.release_lock.Busy() if busy else None))
        self.audit = self.enterContext(patch.object(cd, 'audit'))
        self.enterContext(patch.object(cd, 'admission'))
        # Exercise the real manifest reader without SSH, including revision selection.
        def manifests(*args):
            self.assertEqual(args[:-1], ('argocd', 'app', 'manifests', 'mlflow', '--revision'))
            self.assertIn(args[-1], ('a' * 40, 'b' * 40))
            return (self.path/'components.yaml').read_text()
        self.manifests = self.enterContext(patch.object(cd, 'remote', side_effect=manifests))
        self.verify = self.enterContext(patch.object(cd, 'verify', return_value={'mlflow': self.apps['mlflow']['images']}))
        self.enterContext(patch.object(main.external_refs, 'guard'))
        self.enterContext(patch.object(main, 'git', side_effect=fake_git))
        self.enterContext(patch.object(main, 'authorize'))
        self.enterContext(patch.object(main, 'check_app', side_effect=check))
        self.enterContext(patch.object(main.policy_checks, 'enforce', return_value='ALLOW',
                                       side_effect=main.policy_checks.Deferred('busy') if wait else None))
        def locked():
            main.publish(cd, self.folder, self.repo, 'fake', self.apps,
                         dict(self.plan, gitops_revision='a'*40), ('a' if noop else 'b')*40)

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

    def test_noop_baseline_changed(self):
        with self.assertRaises(main.policy_checks.Deferred):
            self.attempt(moved=True, noop=True)
        self.assertEqual(self.calls, ['ls-remote'])
        self.audit.assert_any_call('batch', 'gitops-baseline-changed', expected='a'*40)
        self.assertEqual(self.swap.call_count, 2)

    def test_failed_sync_retains_lock(self):
        with self.assertRaisesRegex(RuntimeError, 'requires review'):
            self.attempt(failed=True)
        self.assertEqual(self.swap.call_count, 1)
        self.assertNotIn('verified', [c.args[1] for c in self.audit.call_args_list])

    def test_confirmed(self):
        self.attempt()
        self.assertEqual(self.calls, ['ls-remote', 'push', 'ls-remote'])
        self.assertEqual([c.args[-1] for c in self.manifests.call_args_list], ['a' * 40, 'b' * 40])
        for call in self.verify.call_args_list:
            self.assertIn('mlflow', call.kwargs['desired'])
        self.assertEqual(self.swap.call_count, 2)
        events = [c.args[1] for c in self.audit.call_args_list]
        self.assertLess(events.index('gitops-published'), events.index('verified'))


class GitOpsRecovery(unittest.TestCase):
    """Use real local Git ancestry and trees, replacing every network boundary."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.folder / 'repo'
        self.repo.mkdir()
        git = main.git
        git(self.repo, 'init', '-b', 'main')
        commits = []
        self.make_versions(git, commits)
        self.base, self.target = commits
        self.head = self.base
        self.pushes = []
        self.mode = ''
        self.plan = release.preview(release.build_plan(receipt('frontend', 'backend', 'conversion-worker'), feedback=False))
        self.apps = self.plan['applications']
        self.apps['backend'] = self.apps.pop('backend')

        def transport(repo, *args, **kwargs):
            if args[0] == 'ls-remote':
                return self.head + ' refs/heads/main'
            if args[0] == 'push':
                self.assertEqual(args[1], 'origin')
                ref, branch = args[2].split(':')
                self.assertEqual(branch, 'refs/heads/main')
                self.assertEqual(git(repo, 'rev-parse', ref + '^'), self.head)
                self.head = git(repo, 'rev-parse', ref)
                self.pushes.append(self.head)
                if self.mode == 'ambiguous':
                    raise TimeoutError()
                return ''
            return git(repo, *args, **kwargs)

        def verify(app, refs, prior=None, **kw):
            if prior is not None:
                return {} if self.mode == 'mismatch' else prior
            if not refs and self.mode == 'baseline':
                raise RuntimeError('unhealthy baseline')
            if refs and app == 'backend':
                if self.mode == 'concurrent':
                    self.head = 'd'*40
                raise RuntimeError('bad response')
            return {'image': 'new' if refs else 'old'}

        def check(client, app, revision, **kw):
            if self.mode == 'changed' and kw.get('recovering_from'):
                return 'replacement'
            return app

        def mock(obj, method, **kw):
            return self.enterContext(patch.object(obj, method, **kw))
        mock(main.external_refs, 'guard')
        mock(main, 'git', side_effect=transport)
        mock(main, 'authorize')
        mock(main, 'check_app', side_effect=check)
        mock(main.policy_checks, 'enforce', return_value='ALLOW')
        mock(cd, 'remote', side_effect=AssertionError('offline only'))
        mock(main.policy_checks, 'rendered', return_value={'template': {'spec': {'terminationGracePeriodSeconds': 90}}})
        mock(main.worker_drain, 'check_spec')
        self.drain = mock(main.worker_drain, 'wait')
        mock(main.worker_drain, 'verify')
        mock(cd, 'admission')
        mock(cd, 'rendered_images')
        mock(cd, 'capture_recovery', side_effect=lambda app, **kw: verify(app, {}, **kw))
        mock(cd, 'verify', side_effect=verify)
        self.audit = mock(cd, 'audit')
        self.swap = mock(cd, 'swap')

    def attempt(self):
        def locked():
            main.publish(cd, self.folder, self.repo, 'fake', self.apps,
                         dict(self.plan, gitops_revision=self.base), self.target)
        cd.apply(None, self.folder, SHA, self.plan, gitops=locked)

    def make_versions(self, git, commits):
        for version in ('old', 'new'):
            (self.repo/'manifest').write_text(version, encoding='ascii')
            for name in ('frontend', 'backend'):
                directory = self.repo / 'apps' / name
                directory.mkdir(parents=True, exist_ok=True)
                (directory / 'image').write_text(version)
            git(self.repo, 'add', 'manifest', 'apps')
            git(self.repo, '-c', 'user.name=fixture', '-c', 'user.email=test@example.org', 'commit', '-m', version)
            commits.append(git(self.repo, 'rev-parse', 'HEAD'))

    def approved_attempt(self):
        plan = dict(self.plan, gitops_revision=self.base)
        with patch.dict(os.environ, CD_GITOPS_IMAGE_APPS=','.join(self.apps)):
            return cd.apply(None, self.folder, SHA, plan, gitops=lambda: main.promote(
                cd, main.Promotion(self.folder, self.repo, 'fake', self.apps, plan, self.target), approved=plan))

    def test_uncertain_partial_recovery_keeps_lock_and_never_reverts_twice(self):
        self.mode = 'mismatch'
        with self.assertRaisesRegex(RuntimeError, 'requires review'):
            self.approved_attempt()
        self.assertEqual(len(self.pushes), 2)
        self.assertEqual(self.swap.call_count, 1)
        events = [c.args for c in self.audit.call_args_list]
        self.assertEqual({app for app, event in events if event == 'manual-recovery' and app != 'batch'},
                         set(self.apps))
        self.assertFalse({'release-complete', 'service-recovery', 'verified'} & {e for _, e in events})

    def test_recovered_partial_rechecks_kept_services_before_recording(self):
        with patch.object(main, 'verify_release', side_effect=RuntimeError('peer failed after revert')):
            with self.assertRaisesRegex(RuntimeError, 'requires review'):
                self.approved_attempt()
        self.assertEqual(len(self.pushes), 2)
        self.assertEqual(self.swap.call_count, 1)
        events = [c.args[1] for c in self.audit.call_args_list]
        self.assertIn('restored', events)
        self.assertNotIn('service-recovery', events)
        self.assertNotIn('release-complete', events)

    def test_isolated_release_rechecks_peers_on_recovery_revision(self):
        plan = dict(self.plan, gitops_revision=self.base)
        names = ','.join(self.apps)
        with patch.dict(os.environ, CD_GITOPS_IMAGE_APPS=names):
            final = cd.apply(None, self.folder, SHA, plan, gitops=lambda: main.promote(
                cd, main.Promotion(self.folder, self.repo, 'fake', self.apps, plan, self.target), approved=plan))
        self.assertEqual(self.pushes, [self.target, final])
        self.assertEqual(main.git(self.repo, 'show', final + ':apps/backend/image'), 'old')
        self.assertEqual(main.git(self.repo, 'show', final + ':apps/frontend/image'), 'new')
        rows = [c for c in self.audit.call_args_list if c.args[1] == 'verified']
        self.assertEqual({c.args[0] for c in rows}, set(self.apps) - {'backend'})
        self.assertTrue(all(c.kwargs['gitops'] == final for c in rows))
        self.assertEqual(self.swap.call_count, 2)

    def test_partial_release_restores_exact_tree_then_unlocks(self):
        with self.assertRaises(main.Recovered):
            self.attempt()
        self.assertEqual(self.drain.call_count, 4)
        self.assertEqual(self.pushes, [self.target, self.head])
        self.assertEqual(main.git(self.repo, 'rev-parse', self.head + '^'), self.target)
        self.assertEqual(main.git(self.repo, 'rev-parse', self.head + '^{tree}'),
                         main.git(self.repo, 'rev-parse', self.base + '^{tree}'))
        self.assertEqual(self.swap.call_count, 2)
        events = [c.args for c in self.audit.call_args_list]
        self.assertIn(('frontend', 'verified'), events)
        self.assertEqual({app for app, event in events if event == 'restored'}, set(self.apps))
        self.assertNotIn(('batch', 'release-complete'), events)

    def test_failed_baseline_no_write(self):
        self.mode = 'baseline'
        with self.assertRaisesRegex(RuntimeError, 'unhealthy baseline'):
            self.attempt()
        self.assertFalse(self.pushes)
        self.assertEqual(self.swap.call_count, 2)

    def manual(self, mode, pushes=1):
        self.mode = mode
        with self.assertRaisesRegex(RuntimeError, 'requires review'):
            self.attempt()
        self.assertEqual(len(self.pushes), pushes)
        self.assertEqual(self.swap.call_count, 1)
        self.assertNotIn('gitops-restored', [c.args[1] for c in self.audit.call_args_list])

    def test_main_advanced_after_release(self):
        self.manual('concurrent')

    def test_argo_replaced(self):
        self.manual('changed')

    def test_uncertain_write(self):
        self.manual('ambiguous')

    def test_recovery_state_differs(self):
        self.manual('mismatch', 2)

    def test_recovered_ticket_requires_review(self):
        pending = main.pending_cd
        ticket = dict(state='applying', candidate=dict(commit=SHA), approval='old')
        rows = [dict(event='candidate', revision=SHA), dict(event='gitops-restored', gitops=self.head),
                dict(event='drain-released')]
        (self.folder/'deployment.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        with patch.object(pending, 'active', return_value=ticket):
            pending.recovered(self.folder, self.folder, 1)
        result = pending.read(self.folder/pending.PENDING)
        self.assertEqual(result['state'], 'review')
        self.assertNotIn('approval', result)
        self.assertEqual(result['restored_revision'], self.head)

    def test_recovery_gate_checks_owner_and_previous_template(self):
        import retraining_guard as guard
        marker, template = self.folder/'gate', self.folder/'template'
        marker.write_text('target')
        image = 'ml-train-sha-' + SHA + '@sha256:' + 'a'*64
        template.write_text(json.dumps(dict(spec=dict(containers=[dict(
            name='base', image=image, env=[dict(name='ML_TRAINING_GIT_COMMIT', value=SHA)])]))))
        with patch.object(guard, 'GATE', marker), patch.object(guard, 'TEMPLATE', template):
            with self.assertRaises(ValueError):
                guard.finish(image, 'different')
            self.assertTrue(marker.exists())
            self.assertEqual(guard.finish(image, 'target'), 'READY')
            self.assertFalse(marker.exists())

    def test_changed_checkpoint_blocks_compatible_rollback(self):
        apps = {'delta': {}}
        pair = json.dumps({'delta': [SHA, self.base]})
        with patch.object(os, 'environ', dict(os.environ, CD_RECOVERY_PAIRS=pair)), patch.object(
                main.operator_cd, 'legacy_guard'), patch.object(
                cd, 'stream_proof', side_effect=RuntimeError('checkpoint advanced')):
            with self.assertRaisesRegex(RuntimeError, 'checkpoint advanced'):
                main.restore(cd, self.folder, self.repo, 'fake', apps, self.plan, self.base,
                             self.target, {'delta': {}}, {'delta': 'delta'}, None)
        self.assertFalse(self.pushes)
