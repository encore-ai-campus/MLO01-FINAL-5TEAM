"""Offline checks for published receipts and reviewed manual adoption."""
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from test_release import SHA, receipt
import pending_cd as pending
import success


class ReceiptTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(pending.os.environ, CD_GITOPS_ENABLED='true',
                                     CD_GITOPS_IMAGE_APPS='frontend,cart-worker'))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.candidate = dict(receipt('frontend'), gitops_revision='b' * 40)
        self.rows = success.published(self.candidate)
        self.record = pending.make_record(json.dumps(self.candidate), 109, 1)
        self.record.update(state='review', last_reason='preflight-failed')
        self.ledger = success.update(self.root, 'ci', 109, self.rows)

    def test_input_scope(self):
        import receipt_scope as scope
        check = lambda path: scope.independent(self.candidate, [path])
        self.assertTrue(check('infra/srcs/kubernetes/ci-cd/dispatcher/cleanup/policy.yaml'))
        self.assertTrue(check('docs/guide.md'))
        self.assertFalse(check('web/store/views.py'))
        self.assertFalse(check('unknown.file'))
        self.assertFalse(check('infra/srcs/kubernetes/ci-cd/argocd/rollout.py'))

    def test_wrong_build_or_digest(self):
        import receipt_scope as scope
        self.assertTrue(scope.matches(self.record, self.ledger))
        self.assertFalse(scope.matches(dict(self.record, source_build=110), self.ledger))
        self.ledger['services']['frontend']['digest'] = 'sha256:' + '1' * 64
        self.assertFalse(scope.matches(self.record, self.ledger))

    def test_partial_preserves_other_work(self):
        import manual_sync as manual
        self.record['required'] = dict(images={'web': ['frontend', 'cart-worker']}, manifests=['airflow'])
        remaining = manual.remaining(self.record, {'frontend'})
        self.assertEqual(remaining, dict(images={'web': ['cart-worker']}, manifests=['airflow']))

    def test_review_only(self):
        import manual_sync as manual
        for state in ['waiting', 'applying']:
            with self.assertRaises(ValueError):
                manual.targets(dict(self.record, state=state))

    def test_preview_confirmation_and_archive(self):
        import manual_sync as manual
        import baseline
        cd = self.root / 'cd'
        cd.mkdir()
        pending.atomic_write(cd / pending.PENDING, self.record)
        with patch.object(baseline, 'verify', return_value='app-uid'), patch.object(baseline, 'ancestor', return_value=True):
            def run(mode):
                return manual.reconcile(self.root, cd, mode, 301, (SHA, lambda: 'b' * 40))
            preview = run('manual-preview')
            self.assertFalse((cd / 'success.json').exists())
            with self.assertRaises(ValueError):
                run('manual-' + '0' * 64)
            self.assertTrue(run(preview['approval'])['recorded'])
        self.assertFalse((cd / pending.PENDING).exists())
        saved = success.read(cd / 'success.json', 'cd')['services']['frontend']
        self.assertEqual(saved['baseline']['ci_build'], 109)
        self.assertEqual(saved['digest'], self.rows['frontend']['digest'])

    def test_reuse_preserves_source_and_expires_approval(self):
        import receipt_scope as scope
        import release
        out = self.root / 'out'
        out.mkdir()
        new = 'c' * 40
        self.record.update(state='waiting', approval={'stale': True})
        self.record['settings'] = pending.settings()
        pending.atomic_write(self.root / pending.PENDING, self.record)
        with patch.object(pending, 'CI_ROOT', self.root), patch.object(scope, 'unchanged', return_value=True), \
                patch.object(pending, 'dev', return_value=new), patch.object(pending, 'revision', return_value=new), \
                patch.object(success, 'ROOT', self.root):
            self.assertEqual(pending.take(self.root, out, 5), 0)
            saved = pending.read(self.root / pending.PENDING)
            self.assertNotIn('approval', saved)
            self.assertEqual(saved['checkout'], new)
            self.assertEqual(saved['candidate'], self.candidate)
            release.validate_checkout(self.candidate, new, 'plan')
            pending.atomic_write(out / 'plan.json', {
                'commit': SHA, 'applications': {'frontend': {'action': 'sync'},
                                               'cart-worker': {'action': 'guarded'}}})
            self.assertEqual(pending.prepare(self.root, out, 6), 0)
            self.assertEqual(pending.verify(out, 7)['checkout'], new)
            with patch.object(pending, 'dev', return_value='e' * 40), self.assertRaises(ValueError):
                pending.verify(out, 8)

    def test_unverified_changes_and_dags_are_not_reused(self):
        import receipt_scope as scope
        new = 'c' * 40
        with patch.object(scope, 'unchanged', return_value=False):
            self.assertFalse(scope.compatible(self.record, new, self.root))
        with patch.object(scope, 'unchanged', return_value=True):
            self.record['candidate']['manifests'] = ['airflow']
            self.assertFalse(scope.compatible(self.record, new, self.root))

    def test_pending_mixed_scope(self):
        import manual_sync as manual
        import baseline
        cd = self.root / 'cd'
        cd.mkdir()
        path = cd / pending.PENDING
        pending.atomic_write(path, self.record)

        def observed(name, *_):
            if name != 'frontend':
                raise RuntimeError('not ready')
            return 'uid'
        with patch.object(baseline, 'verify', side_effect=observed), patch.object(baseline, 'ancestor', return_value=True):
            refs = (SHA, lambda: 'b' * 40)
            preview = manual.reconcile(self.root, cd, 'manual-preview', 301, refs)
            manual.reconcile(self.root, cd, preview['approval'], 302, refs)
        self.assertEqual(pending.read(path)['required']['images'], {'web': ['cart-worker']})
        self.assertEqual(set(success.read(cd / 'success.json', 'cd')['services']), {'frontend'})

    def test_redacted_holds(self):
        import notify_cd
        events = [dict(event='service-held', app='frontend', decision='WAIT', reason='secret text')]
        self.assertEqual(notify_cd.held_details(events, {'frontend'}, 'WAIT'), ['frontend · 검사 결과 확인'])
        self.assertFalse(notify_cd.held_details(events, {'frontend'}, 'BLOCK'))

    def test_timer_guards(self):
        job = Path(pending.__file__).with_name('Jenkinsfile').read_text(encoding='utf8')
        self.assertIn("cron('H/5 * * * *')", job)
        self.assertIn("causes.every", job)
        self.assertIn("return schedule != ''", job)
        self.assertIn("currentBuild.result = 'NOT_BUILT'", job)

    def test_only_exact_recovery_pairs(self):
        import rollout
        pairs = {'redis-consumer': [[SHA, 'b' * 40], ['e' * 40, 'c' * 40]]}
        with patch.dict(pending.os.environ, CD_RECOVERY_PAIRS=json.dumps(pairs)):
            rollout.require_recovery(['redis-consumer'], SHA, 'b' * 40)
            with self.assertRaises(RuntimeError):
                rollout.require_recovery(['redis-consumer'], SHA, 'c' * 40)

    def test_catchup_only_exact_publication(self):
        success.remember_publication(self.root, self.candidate, 109)
        payload = success.undeployed(self.root, self.root / 'cd', SHA, set())
        with patch.object(pending, 'CI_ROOT', self.root), patch.dict(pending.os.environ, CD_TRIGGER_ENABLED='true'):
            record = pending.recall(payload, 100)
            self.assertNotIn('approval', record)
            self.assertEqual(record['source_build'], 109)
            self.assertEqual(record['candidate'], self.candidate)
            self.assertIsNone(pending.recall(dict(payload, manifests=['airflow']), 100))
            self.assertIsNone(pending.recall(dict(payload, images={'web': ['frontend']}), 100))
            success.remember_publication(self.root, self.candidate, 108)
            self.assertIsNone(pending.recall(payload, 100))

    def test_independent_invalid_policy(self):
        from unittest.mock import Mock
        import gitops_main as main
        self.enterContext(patch.dict(pending.os.environ, CD_GITOPS_IMAGE_APPS="frontend,backend"))
        apps = {name: dict(action='sync', images={name: 'test'}) for name in ('frontend', 'backend')}
        plan = dict(commit=SHA, gitops_revision='b'*40, applications=apps)
        decisions = [ValueError('unavailable'), dict(decision='ALLOW', services={})]
        with patch.object(main, 'check_app'), patch.object(main.policy_checks, 'observe', return_value={}), \
                patch.object(main.deployment_policy, 'evaluate', side_effect=decisions):
            self.assertEqual(set(main.select_ready(Mock(), plan, apps)), {'backend'})
        self.assertEqual(len(plan['applications']), 2)

    def test_redis_both_deployments(self):
        import baseline
        import manual_sync as manual
        import policy_checks
        import yaml
        cd = baseline.rollout
        ref = self.rows['frontend']['image']
        name = 'redis-consumer'
        facts = dict.fromkeys(('matching_run', 'writer_topology_ok', 'checkpoint_valid',
                               'batches_committed', 'caught_up'), True)
        docs = []
        for app, key in [(name, name), ('redis-recovery-watcher', 'watcher')]:
            pod = dict(containers=[dict(name=key, image=ref)])
            docs.append(dict(kind='Deployment', metadata=dict(name=app), spec=dict(template=dict(spec=pod))))
        specs = {doc['metadata']['name']: doc['spec'] for doc in docs}

        def inspect(app, target, image, desired, probe):
            actual, _ = cd.deployment_images(app, target, specs[app], image, desired)
            return actual, None, None
        with patch.object(baseline.gitops_main, 'check_app', return_value='uid'), \
                patch.object(cd, 'remote', return_value=yaml.safe_dump_all(docs)), \
                patch.object(cd, 'inspect_deploy', side_effect=inspect), \
                patch.object(policy_checks, 'streaming', return_value=facts):
            self.assertEqual(manual.evidence(name, dict(image=ref), SHA), 'uid')
            facts['caught_up'] = False
            with self.assertRaises(ValueError):
                manual.evidence(name, dict(image=ref), SHA)

    def test_recovery_report_binding(self):
        import discord_approval as approval
        import recovery_review
        plan = dict(commit=SHA, gitops_revision='b'*40, applications={'mlflow': dict(action='sync', images={})})
        pending.atomic_write(self.root/'plan.json', plan)
        pending.atomic_write(self.root/'candidate.json', self.candidate)
        with patch.dict(pending.os.environ, CD_RECOVERY_PAIRS='{}'):
            report = recovery_review.review(plan, self.root/'cd')
        path = self.root/'recovery-review.json'
        pending.atomic_write(path, report)
        self.assertEqual(approval.load_request(self.root, display=True)[0]['recovery_review_required'], ['mlflow'])
        pending.atomic_write(path, dict(report, plan_hash='0'*64))
        with self.assertRaises(ValueError):
            approval.load_request(self.root, display=True)
