"""Exercise the persisted retry cycle with temporary storage and fake dev revisions."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_release import ARGO, SHA, receipt, release, persist_scope
from test_success import evidence
import pending_cd as pending
import gitops_main as main
import rollout as cd


class PendingCD(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.path / 'pvc'
        self.root.mkdir()
        self.out = self.workspace('initial')
        self.candidate = dict(receipt('frontend'), base='b'*40, checks=['web'])
        self.plan = release.build_plan(self.candidate, feedback=False)
        self.write(self.out, self.candidate)
        self.now = int(time.time())
        self.env = {'BUILD_NUMBER': '8', 'CD_RECHECK_ENABLED': 'true', 'CD_APPLY_ENABLED': 'true',
                    'CD_DISCORD_PRIMARY_APPROVER_ID': '12345678901234567',
                    'CD_DISCORD_GUILD_ID': '42', 'CD_DISCORD_CHANNEL_ID': '43'}
        self.enterContext(patch.dict(pending.os.environ, self.env, clear=True))
        self.local = self.enterContext(patch.object(pending, 'revision', return_value=SHA))
        self.remote = self.enterContext(patch.object(pending, 'dev', return_value=SHA))

    def current_gitops_candidate(self):
        pending.os.environ['CD_GITOPS_ENABLED'] = 'true'
        pending.os.environ['CD_GITOPS_IMAGE_APPS'] = 'frontend,backend'
        older = dict(receipt('frontend'), gitops_revision='b'*40)
        old = pending.make_record(json.dumps(older), 19, self.now)
        old['approval'] = {'old': True}
        pending.atomic_write(self.root / pending.PENDING, old)
        head = 'c'*40
        self.local.return_value = self.remote.return_value = head
        incoming = dict(receipt('backend', sha=head), gitops_revision='b'*40)
        self.plan = release.build_plan(incoming, feedback=True)
        self.write(self.out, incoming)
        return head, incoming

    def test_latest_gitops_candidate_reaches_approval_without_unrelated_image(self):
        head, incoming = self.current_gitops_candidate()
        self.assertEqual(pending.register(self.root, self.out, self.now, 20), 0)
        self.assertEqual(pending.prepare(self.root, self.out, self.now), 0)
        ticket = pending.verify(self.out, self.now)
        self.assertEqual(ticket['candidate'], incoming)
        self.assertNotIn('approval', ticket)
        self.assertEqual(set(ticket['required']['images']), {'web', 'api'})
        self.remote.return_value = 'd'*40
        with self.assertRaisesRegex(ValueError, 'current dev'):
            pending.verify(self.out, self.now)
        self.remote.return_value = head
        self.assertTrue(pending.keep_remaining(ticket, self.plan))
        self.assertEqual(ticket['required']['images'], {'web': ['frontend']})
        self.assertEqual(ticket['state'], 'waiting')
        self.assertTrue(ticket['rebuild_only'])

    def test_gitops_partial_keeps_airflow_dag_and_image_together(self):
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_GITOPS_IMAGE_APPS='airflow')
        candidate = dict(receipt('ml'), gitops_revision='b'*40)
        with patch.object(pending, 'allowed_targets', return_value={'airflow', 'airflow-worker-release'}):
            record = pending.make_record(json.dumps(candidate), 19, self.now)
            record['required'] = {'images': {'ml-train': ['airflow-worker-release']}, 'manifests': ['airflow']}
            self.assertFalse(pending.candidate_ready(candidate, record))
            self.assertFalse(pending.candidate_ready(dict(candidate, images={}, manifests=['airflow']), record))

    def test_gitops_finish_with_no_deployment_clears_approval(self):
        self.current_gitops_candidate()
        self.assertEqual(pending.register(self.root, self.out, self.now, 20), 0)
        self.assertEqual(pending.prepare(self.root, self.out, self.now), 0)
        path = self.root / pending.PENDING
        record = pending.read(path)
        pending.atomic_write(path, dict(record, approval={'prior': True}))
        pending.atomic_write(self.out / 'cd-success.json', pending.success.read(self.root/'success.json', 'cd'))
        self.audit(self.out, 'nothing-to-deploy')
        with patch.object(pending.success, 'deployed', return_value={}), patch.object(pending.success, 'dag_receipt', return_value=None):
            self.assertEqual(pending.finish(self.root, self.out, self.now), 3)
        saved = pending.read(path)
        self.assertEqual(saved['required'], record['required'])
        self.assertEqual(saved['state'], 'review')
        self.assertNotIn('approval', saved)

    def test_replan_preserves_uncovered_and_reuses_current_ledger_receipt(self):
        head, _ = self.current_gitops_candidate()
        self.assertEqual(pending.register(self.root, self.out, self.now, 20), 0)
        pending.os.environ['CD_TUNNEL_WINDOW'] = 'changed'
        timer = self.workspace('replan')
        self.assertEqual(pending.take(self.root, timer, self.now+1), 0)
        path = self.root / pending.PENDING
        record = pending.read(path)
        self.assertEqual(set(record['required']['images']), {'api', 'web'})
        self.assertTrue(pending.keep_remaining(record, self.plan))
        pending.atomic_write(path, record)
        ci_root = self.workspace('ledger')
        self.enterContext(patch.object(pending, 'CI_ROOT', ci_root))
        web = receipt('frontend', sha=head)['images']['web']['image']
        pending.success.update(ci_root, 'ci', 22, {'frontend': pending.success.receipt(head, web, 'web')})
        retry = self.workspace('remaining')
        self.assertEqual(pending.take(self.root, retry, self.now+2), 4)
        payload = pending.read(retry / pending.REBUILD)
        self.assertEqual(payload['images'], {'web': ['frontend']})
        self.assertEqual(payload['published'], {'web': web})
        again = self.workspace('dedup')
        self.assertEqual(pending.take(self.root, again, self.now+3), 4)
        self.assertFalse((again / pending.REBUILD).exists())

    def workspace(self, name):
        out = self.path / name
        out.mkdir()
        return out

    def write(self, out, candidate):
        (out / 'candidate.json').write_bytes((json.dumps(candidate, indent=2) + '\n').encode())
        (out / 'plan.json').write_bytes((json.dumps(self.plan, indent=2) + '\n').encode())

    def audit(self, out, *events):
        rows = [dict(event='candidate', revision=SHA)]
        rows.extend(dict(event=event, reason='protected job active') for event in events)
        (out / 'deployment.jsonl').write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')

    def register(self):
        self.assertEqual(pending.register(self.root, self.out, self.now, 19), 0)
        self.assertEqual(pending.prepare(self.root, self.out, self.now), 0)

    def waiting(self):
        self.register()
        self.audit(self.out, 'deferred')
        pending.save(self.root, self.out, self.now)
        return self.root / pending.PENDING

    def load_new(self, name='next', age=300):
        out = self.workspace(name)
        self.assertEqual(pending.take(self.root, out, self.now + age), 0)
        (out / 'plan.json').write_bytes((self.out / 'plan.json').read_bytes())
        return out

    def test_backend_only_first_release_preserves_other_receipts(self):
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_BACKEND_ONLY_REVISION=SHA)
        candidate = dict(receipt(feedback=True), gitops_revision='b'*40)
        persist_scope(self, candidate)
        published = pending.success.published(candidate)
        self.assertEqual(pending.allowed_targets(), {'backend'})
        self.assertEqual(pending.intents(candidate), ({'api': {'backend'}}, set()))
        self.assertFalse(pending.eligible(dict(receipt('frontend'), gitops_revision='b'*40)))
        plan = release.preview(release.build_plan(candidate, feedback=True, profile='spark-nov-full', streams=True))
        self.assertEqual(pending.discord_approval.approval_fields(plan)[1], 'backend')
        self.assertEqual(set(pending.success.deployed(candidate, plan, evidence(plan))), {'backend'})
        self.assertEqual(pending.success.published(candidate), published)
        plan['applications']['frontend']['action'] = 'sync'
        with self.assertRaises(ValueError):
            main.deployment_policy.targets(plan)

    def test_backend_only_rejects_other_revisions_and_invalid_scope(self):
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_BACKEND_ONLY_REVISION=SHA)
        candidate = dict(receipt('backend'), gitops_revision='b'*40)
        original = pending.settings()
        pending.os.environ['CD_BACKEND_ONLY_REVISION'] = 'f'*40
        self.assertNotEqual(original, pending.settings())
        self.assertFalse(pending.eligible(candidate))
        with self.assertRaises(ValueError):
            release.build_plan(candidate, feedback=True)
        pending.os.environ['CD_BACKEND_ONLY_REVISION'] = 'invalid'
        with self.assertRaises(ValueError):
            pending.allowed_targets()

    def test_image_scope_all_registered_except_tunnel(self):
        from test_release import ci
        apps = ci.APPLICATIONS - {'cloudflared'}
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_STREAM_ENABLED='true',
                                  CD_GITOPS_IMAGE_APPS=','.join(sorted(apps)))
        candidate = dict(receipt(feedback=True, manifests=['cloudflared']), gitops_revision='b'*40)
        candidate['images']['data06']['targets'].append('live-decision')
        persist_scope(self, candidate)
        plan = release.build_plan(candidate, feedback=True, streams=True, profile='spark-nov-full')
        selected, excluded = main.deployment_policy.targets(plan)
        self.assertEqual(set(selected), apps | {'airflow-worker-release'})
        self.assertEqual(pending.allowed_targets(), set(selected))
        self.assertEqual(excluded['cloudflared'], 'hold-cutover')
        self.assertEqual(excluded['spark'], 'inactive-profile')
        self.assertNotIn('cloudflared', pending.discord_approval.approval_fields(plan)[1])
        report = main.deployment_policy.evaluate(plan, {})
        self.assertEqual(report['decision'], 'BLOCK')
        for name, rule in selected.items():
            if rule.required or rule.wait_for:
                self.assertEqual(report['services'][name]['decision'], 'BLOCK', name)
        plan['suspended_operator'] = {'spark-decision': {}}
        with self.assertRaisesRegex(ValueError, 'Operator'):
            main.deployment_policy.targets(plan)

    def test_image_scope_restricts_shared_images_and_pending_approval(self):
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_GITOPS_IMAGE_APPS='cart-worker,replay')
        candidate = dict(receipt('frontend', 'redis-consumer'), gitops_revision='b'*40)
        persist_scope(self, candidate)
        settings = pending.settings()
        self.assertEqual(pending.intents(candidate), ({'web': {'cart-worker'}, 'data06': {'replay'}}, set()))
        plan = release.build_plan(candidate, feedback=True, profile='spark-nov-full')
        self.assertEqual(set(main.deployment_policy.targets(plan)[0]), {'cart-worker', 'replay'})
        pending.os.environ['CD_GITOPS_IMAGE_APPS'] = 'frontend,redis-consumer'
        self.assertNotEqual(settings, pending.settings())
        self.assertEqual(pending.allowed_targets(), {'frontend'})
        with self.assertRaisesRegex(ValueError, 'handover'):
            main.deployment_policy.targets(plan)
        pending.os.environ['CD_STREAM_ENABLED'] = 'true'
        self.assertEqual(pending.allowed_targets(), {'frontend', 'redis-consumer'})

    def test_image_scope_rejects_unknown_and_honors_pin(self):
        pending.os.environ.update(CD_GITOPS_ENABLED='true')
        self.assertNotIn('cloudflared', pending.allowed_targets())
        for raw in ('', 'backend,', 'frontend,frontend', 'cloudflared', 'spark', 'spark-decision',
                    'spark-delta', 'airflow-worker-release', '*', 'unknown'):
            pending.os.environ['CD_GITOPS_IMAGE_APPS'] = raw
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                pending.allowed_targets()
        pending.os.environ.update(CD_BACKEND_ONLY_REVISION=SHA, CD_GITOPS_IMAGE_APPS='backend,airflow')
        self.assertEqual(pending.allowed_targets(), {'backend'})
        pending.os.environ['CD_GITOPS_IMAGE_APPS'] = 'frontend'
        with self.assertRaises(ValueError):
            pending.allowed_targets()

    def test_cutover_filters_only_cd_not_publication_or_checks(self):
        pending.os.environ['CD_GITOPS_ENABLED'] = 'true'
        candidate = dict(receipt(feedback=True), gitops_revision='b'*40)
        persist_scope(self, candidate)
        published = pending.success.published(candidate)
        self.assertIn('cart-worker', published)
        self.assertIn('airflow-worker-release', published)
        self.assertTrue(pending.eligible(candidate))
        plan = release.preview(release.build_plan(candidate, feedback=True, profile='spark-nov-full'))
        selected, excluded = main.deployment_policy.targets(plan)
        self.assertEqual(set(selected), {'frontend', 'backend'})
        self.assertEqual(excluded['cart-worker'], 'hold-cutover')
        self.assertEqual(excluded['airflow'], 'hold-cutover')
        self.assertEqual(excluded['feedback-bronze-1216'], 'hold-stream')
        self.assertEqual(pending.discord_approval.approval_fields(plan)[1], 'backend, frontend')
        deployed = pending.success.deployed(candidate, plan, evidence(plan))
        self.assertEqual(set(deployed), {'frontend', 'backend'})
        self.assertEqual(pending.success.published(candidate), published)
        plan['applications']['cart-worker']['action'] = 'sync'
        with self.assertRaisesRegex(ValueError, 'handover'):
            main.deployment_policy.targets(plan)
        candidate['images']['web']['targets'] = ['frontend']
        with self.assertRaisesRegex(ValueError, 'targets differ'):
            release.build_plan(candidate, feedback=True)

    def test_cutover_only_stream_with_handover_can_be_guarded(self):
        pending.os.environ['CD_GITOPS_ENABLED'] = 'true'
        candidate = dict(receipt('spark', feedback=True), gitops_revision='b'*40)
        self.assertFalse(pending.eligible(candidate))
        pending.os.environ['CD_STREAM_ENABLED'] = 'true'
        self.assertTrue(pending.eligible(candidate))
        plan = release.build_plan(candidate, feedback=True, streams=True, profile='spark-nov-full')
        selected, _ = main.deployment_policy.targets(plan)
        self.assertEqual(set(selected), {'feedback-bronze-1216'})
        self.assertEqual(plan['applications']['feedback-bronze-1216']['action'], 'guarded')
        self.assertEqual(pending.intents(candidate), ({'spark-stream': {'feedback-bronze-1216'}}, set()))
        self.assertFalse(pending.eligible(dict(receipt('redis-consumer'), gitops_revision='b'*40)))

    def test_cutover_skips_unconverted_and_keeps_waiting(self):
        pending.os.environ['CD_GITOPS_ENABLED'] = 'true'
        candidate = dict(receipt('ml', 'mlflow'), gitops_revision='b'*40)
        self.write(self.out, candidate)
        path = self.root / pending.PENDING
        self.assertFalse(pending.eligible(candidate))
        self.assertEqual(pending.register(self.root, self.out, self.now, 19), 3)
        self.assertFalse(path.exists())
        pending.atomic_write(path, pending.make_record(json.dumps(candidate), 18, self.now))
        before = path.read_bytes()
        self.assertEqual(pending.take(self.root, self.workspace('timer'), self.now+1), 3)
        self.assertEqual(pending.register(self.root, self.out, self.now+1, 19), 3)
        self.assertEqual(path.read_bytes(), before)
        self.remote.assert_not_called()

    def test_cutover_rebuild_filters_old_scope_and_invalidates_approval(self):
        pending.os.environ['CD_GITOPS_ENABLED'] = 'true'
        candidate = dict(receipt('frontend', 'ml'), gitops_revision='b'*40)
        policy = main.deployment_policy
        with patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'cart-worker', 'airflow'}):
            record = pending.make_record(json.dumps(candidate), 17, self.now)
            record.update(required=pending.union(record, candidate), approval={'old': True})
        path = self.root / pending.PENDING
        pending.atomic_write(path, record)
        timer = self.workspace('timer')
        self.assertEqual(pending.take(self.root, timer, self.now+1), 0)
        self.assertNotIn('approval', pending.read(path))
        self.remote.return_value = 'e'*40
        self.assertEqual(pending.take(self.root, timer, self.now+2), 4)
        payload = pending.read(timer / pending.REBUILD)
        self.assertEqual(payload['images'], {'web': ['frontend']})
        self.assertEqual(payload['published'], {})
        self.assertEqual(pending.read(path)['candidate'], candidate)

    def test_merged_rebuild_requires_every_cause_from_cd(self):
        script = (ARGO.parent / 'dispatcher/Jenkinsfile').read_text(encoding='utf8')
        guard = script[script.index('def trustedCarryCauses('):script.index('pipeline {')]
        self.assertIn('if (!causes)', guard)
        self.assertIn('for (def cause : causes)', guard)
        self.assertIn("cause.upstreamProject != 'team5-cd'", guard)
        self.assertIn("cause._class != 'org.jenkinsci.plugins.workflow.support.steps.build.BuildUpstreamCause'", guard)
        self.assertIn('cause.upstreamBuild <= 0', guard)
        gate = script[script.index('if (params.CD_CARRY_JSON)'):script.index("writeFile file: '.cd-carry.json'")]
        self.assertIn('!trusted || !trustedCarryCauses(currentBuild.getBuildCauses())', gate)
        self.assertNotIn('causes[0]', gate)

    def test_ci_checks_scope_after_storing_full_receipt(self):
        script = (ARGO.parent / 'dispatcher/Jenkinsfile').read_text(encoding='utf8')
        check = script.index('pending_cd.py eligible')
        self.assertLess(script.index('success.py ci\''), check)
        self.assertLess(check, script.index("build job: 'team5-cd'"))
        args = ['pending_cd.py', 'eligible']
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_APPLY_ENABLED='false')
        with patch.object(pending.success, 'OUT', self.out), patch('sys.argv', args):
            for job, expected in [('frontend', 0), ('backend', 0), ('ml', 3), ('day-close', 3)]:
                self.write(self.out, dict(receipt(job), gitops_revision='b'*40))
                self.assertEqual(pending.main(), expected)
        self.assertFalse((self.root / pending.PENDING).exists())

    def test_gitops_revalidation(self):
        pending.os.environ['CD_GITOPS_ENABLED'] = 'true'
        self.candidate['gitops_revision'] = 'bad'
        self.write(self.out, self.candidate)
        with self.assertRaises(ValueError):
            pending.register(self.root, self.out, self.now, 19)
        self.candidate['gitops_revision'] = 'b'*40
        self.write(self.out, self.candidate)
        with self.assertRaisesRegex(ValueError, 'baselines differ'):
            pending.discord_approval.load_request(self.out)
        self.plan = release.build_plan(self.candidate, feedback=False)
        self.write(self.out, self.candidate)
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'true'
        self.register()
        _, binding = pending.discord_approval.load_request(self.out)
        approval = dict(**binding, decision='approve', build='8', user_id=12345678901234567, guild_id=42, channel_id=43,
                        time=datetime.fromtimestamp(self.now - 2, timezone.utc).isoformat())
        pending.atomic_write(self.out / 'discord-approval.json', approval)
        self.audit(self.out, 'gitops-baseline-changed', 'deferred')
        pending.save(self.root, self.out, self.now)
        out = self.workspace('scheduled')
        self.assertEqual(pending.take(self.root, out, self.now + 30), 4)
        payload = pending.read(out / pending.REBUILD)
        self.assertEqual(payload['published']['web'], self.candidate['images']['web']['image'])
        self.assertFalse((out / 'candidate.json').exists())
        self.assertTrue(pending.read(self.root / pending.PENDING)['rebuild_only'])
        self.assertNotIn('approval', pending.read(self.root / pending.PENDING))
        self.candidate['gitops_revision'] = 'c'*40
        self.plan = release.build_plan(self.candidate, feedback=False)
        self.write(out, self.candidate)
        self.assertEqual(pending.register(self.root, out, self.now + 60, 20), 0)
        record = pending.read(self.root / pending.PENDING)
        self.assertEqual(record['candidate']['gitops_revision'], 'c'*40)
        self.assertNotIn('approval', record)
        self.assertNotIn('rebuild_only', record)
        pending.prepare(self.root, out, self.now + 60)
        self.assertFalse(pending.restore_approval(out, self.now + 60))
        pending.atomic_write(out / 'discord-approval.json', approval)
        with self.assertRaises(ValueError):
            pending.discord_approval.verify(out)

    def test_agent_loss_before_rollout_keeps_candidate_until_verified_success(self):
        path = self.waiting()
        out = self.load_new()
        self.assertTrue(path.exists())
        self.assertEqual((out / 'candidate.json').read_bytes(), (self.out / 'candidate.json').read_bytes())
        # Jenkins dies before or after plan validation. Another workspace reads the same candidate.
        pending.prepare(self.root, out, self.now + 300)
        out = self.load_new('replacement', 600)
        pending.prepare(self.root, out, self.now + 600)
        pending.begin(self.root, out, self.now + 600, self.plan)
        self.audit(out, 'locked', 'deferred')
        pending.save(self.root, out, self.now + 600)
        record = pending.read(path)
        self.assertEqual((record['attempts'], record['created'], record['source_build']), (2, self.now, 19))

        final = self.load_new('final', 900)
        pending.prepare(self.root, final, self.now + 900)
        pending.begin(self.root, final, self.now + 900, self.plan)
        rows = evidence(self.plan) + [dict(event='release-complete')]
        (final / 'deployment.jsonl').write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')
        records = pending.success.deployed(self.candidate, self.plan, rows)
        summary = pending.success.update(self.root, 'cd', 8, records)
        pending.atomic_write(final / 'cd-success.json', summary)
        pending.finish(self.root, final, self.now + 900)
        self.assertFalse(path.exists())

    def staging(self, job='frontend', *, compatible=True):
        base = 'b' * 40
        self.candidate = dict(receipt(job), gitops_revision=base)
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_MANAGE_PENDING='true')
        if job == 'ml':
            policy = main.deployment_policy
            self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'airflow'}))
        if job == 'ml' and compatible:
            pending.os.environ['CD_RECOVERY_PAIRS'] = json.dumps({'airflow': [SHA, base]})
        self.plan = release.build_plan(self.candidate, feedback=False)
        self.write(self.out, self.candidate)
        self.register()
        self.path_record = self.root / pending.PENDING
        pending.atomic_write(self.path_record, dict(pending.read(self.path_record), approval={'old': True}))
        self.folder = self.path / 'work'
        self.folder.mkdir()
        if job == 'ml':
            directory = self.folder / 'repo/apps/airflow'
            directory.mkdir(parents=True)
            (directory/'worker-release.yaml').write_bytes((release.K8S/'airflow/worker-release.yaml').read_bytes())

        def mock(obj, name, **kwargs):
            return self.enterContext(patch.object(obj, name, **kwargs))

        self.enterContext(patch.object(pending.success, 'ROOT', self.root))
        self.enterContext(patch.object(pending.success, 'OUT', self.out))
        self.enterContext(patch.object(main.discord_approval, 'OUT', self.out))
        self.enterContext(patch.object(cd, 'REPORT', self.out / 'deployment.jsonl'))
        mock(pending.success, 'require_mount')
        mock(main, 'authorize')
        mock(main, 'commit', return_value='c'*40)
        self.git = mock(main, 'git', side_effect=['', base, base + ' refs/heads/main', TimeoutError()])
        mock(main, 'check_app', return_value='uid')
        mock(main.policy_checks, 'enforce', return_value='ALLOW')
        mock(main.operator_cd, 'legacy_guard')
        mock(main.policy_checks, 'rendered', return_value={'template': {'spec': {'terminationGracePeriodSeconds': 90}}})
        mock(main.worker_drain, 'check_spec')
        mock(main.worker_drain, 'wait')
        mock(main.worker_drain, 'verify')
        mock(cd, 'validate_probe')  # Separate protocol tests exercise the SSH allowlist.
        mock(cd, 'remote', side_effect=AssertionError('offline only'))
        mock(cd, 'capture_recovery', return_value={})
        mock(cd, 'verify', return_value={})
        mock(cd, 'rendered_images')
        mock(cd, 'admission')
        self.swap = mock(cd, 'swap')
        self.cleanup = mock(main.worker_drain, 'cleanup', return_value=set())
        self.guard = mock(main.external_refs, 'guard')
        self.gate = mock(main, 'gate')
        cd.audit('batch', 'candidate', revision=SHA, owner=self.folder.name)

    def test_transient_screening_uses_existing_timer_before_any_write(self):
        self.staging()
        timeout = cd.subprocess.TimeoutExpired('ssh', 10)
        transport = cd.RemoteFailure(cd.subprocess.CompletedProcess([], 255))
        for cause in (timeout, transport):
            with self.subTest(cause=cause), patch.object(main, 'check_app', side_effect=cause), \
                    self.assertRaisesRegex(main.policy_checks.Deferred, 'ssh-transport'):
                main.screen_targets(cd, self.plan, {'frontend': self.plan['applications']['frontend']})
        with patch.object(cd, 'validate_probe', side_effect=transport), \
                self.assertRaisesRegex(main.policy_checks.Deferred, 'ssh-transport'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.swap.assert_not_called()
        self.assertEqual(self.git.call_count, 2)
        cd.audit('batch', 'deferred', reason='ssh-transport')
        pending.save(self.root, self.out, self.now)
        record = pending.read(self.path_record)
        self.assertEqual((record['state'], record['last_reason']), ('waiting', 'ssh-transport'))
        self.load_new()

    def test_denied_screening_requires_review_not_repeated_approval(self):
        self.staging()
        denied = cd.RemoteFailure(cd.subprocess.CompletedProcess([], 1, stderr='GitOps SSH request denied or failed'))
        with patch.object(cd, 'validate_probe', side_effect=denied), self.assertRaises(cd.RemoteFailure):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.swap.assert_not_called()
        record = pending.read(self.path_record)
        self.assertEqual((record['state'], record['last_reason']), ('review', 'ssh-denied-or-probe-failed'))
        self.assertNotIn('approval', record)
        self.assertEqual(pending.take(self.root, self.workspace('timer'), self.now+300), 3)

    def test_all_blocked_targets_stop_automatic_requests(self):
        self.staging()
        apps = {name: self.plan['applications'][name] for name in ('frontend', 'cart-worker')}
        with patch.object(main, 'select_ready', side_effect=main.PreflightBlocked('blocked')), \
                self.assertRaises(main.PreflightBlocked):
            main.screen_targets(cd, self.plan, apps)
        self.assertEqual(pending.read(self.path_record)['state'], 'review')
        self.assertEqual(pending.take(self.root, self.workspace('timer'), self.now+300), 3)

    def test_blocked_screening_cannot_reset_an_inflight_ticket(self):
        self.staging()
        pending.begin(self.root, self.out, self.now, self.plan)
        before = self.path_record.read_bytes()
        with self.assertRaises(ValueError):
            pending.hold_screening(self.plan, 'preflight')
        self.assertEqual(self.path_record.read_bytes(), before)

    def test_missing_recovery_prevents_apply_and_repeated_approval(self):
        self.staging('ml', compatible=False)
        with patch.object(main.configmap_recovery, 'preflight') as maps, \
                self.assertRaisesRegex(RuntimeError, 'airflow'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        maps.assert_not_called()
        self.swap.assert_not_called()
        self.gate.assert_not_called()
        record = pending.read(self.path_record)
        self.assertEqual(record['state'], 'review')
        self.assertEqual(record['candidate'], self.candidate)
        self.assertNotIn('approval', record)
        self.assertEqual(pending.take(self.root, self.workspace('timer'), self.now+300), 3)
        new = self.workspace('approved-again')
        self.write(new, self.candidate)
        self.assertEqual(pending.register(self.root, new, self.now+310, 20), 0)
        self.assertEqual(pending.prepare(self.root, new, self.now+310), 0)
        self.assertFalse(pending.restore_approval(new, self.now+310))

    def test_recovery_block_cannot_overwrite_an_applying_ticket(self):
        self.staging('ml', compatible=False)
        pending.begin(self.root, self.out, self.now, self.plan)
        before = self.path_record.read_bytes()
        with self.assertRaises(ValueError):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.assertEqual(self.path_record.read_bytes(), before)
        self.swap.assert_not_called()

    def test_direct_snapshot_failure_only_reviews_after_unlock(self):
        self.register()
        pending.begin(self.root, self.out, self.now, self.plan)
        path = self.root / pending.PENDING
        state = []
        def swap(*args):
            state.append(pending.read(path)['state'])

        with patch.object(pending.success, 'ROOT', self.root), patch.object(pending.success, 'OUT', self.out), \
                patch.object(cd, 'REPORT', self.out / 'deployment.jsonl'), patch.object(cd, 'swap', side_effect=swap), \
                patch.object(cd, 'admission'), patch.object(cd.worker_drain, 'cleanup', return_value=set()), \
                patch.object(cd.subprocess, 'run', side_effect=cd.subprocess.CalledProcessError(1, 'snapshot')), \
                self.assertRaises(cd.subprocess.CalledProcessError):
            cd.apply('candidate', self.path, SHA, self.plan, on_preflight_failure=cd.review_pending)
        self.assertEqual(state, ['applying', 'applying'])
        self.assertEqual(pending.read(path)['state'], 'review')

    def test_preflight_failure_releases_ticket_for_next_build(self):
        self.staging()
        self.guard.side_effect = RuntimeError('missing reference')
        with self.assertRaisesRegex(RuntimeError, 'missing reference'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.assertEqual(self.git.call_count, 2)
        self.assertEqual(self.swap.call_count, 2)
        self.cleanup.assert_called_once()
        record = pending.read(self.path_record)
        self.assertEqual(record['state'], 'review')
        self.assertNotIn('approval', record)
        self.assertEqual(record['candidate'], self.candidate)
        self.assertEqual(pending.audit_rows(self.out)[-1]['event'], 'preflight-failed')
        self.assertEqual(pending.take(self.root, self.workspace('timer'), self.now+300), 3)
        new = self.workspace('new')
        self.write(new, self.candidate)
        self.assertEqual(pending.register(self.root, new, self.now+310, 20), 0)
        self.assertEqual(pending.prepare(self.root, new, self.now+310), 0)
        self.assertFalse(pending.restore_approval(new, self.now+310))

    def test_preflight_preserves_uncovered_targets(self):
        self.staging()
        self.guard.side_effect = RuntimeError('missing reference')
        with self.assertRaises(RuntimeError):
            main.prepare(cd, self.folder, self.plan, 'fake')
        new = self.workspace('other')
        self.write(new, dict(receipt('backend'), gitops_revision='b'*40))
        self.assertEqual(pending.register(self.root, new, self.now+1, 20), 4)
        self.assertEqual(set(pending.read(new/pending.REBUILD)['images']), {'web', 'api'})

    def test_preflight_drain_cleanup_failed(self):
        self.staging()
        self.guard.side_effect = RuntimeError('missing reference')
        self.cleanup.return_value = {'cart-worker'}
        with self.assertRaisesRegex(RuntimeError, 'worker drain cleanup'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.assertEqual(pending.read(self.path_record)['state'], 'applying')

    def test_preflight_unlock_failed(self):
        self.staging()
        self.guard.side_effect = RuntimeError('missing reference')
        self.swap.side_effect = [None, RuntimeError('unlock uncertain')]
        with self.assertRaisesRegex(RuntimeError, 'unlock uncertain'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.assertEqual(pending.read(self.path_record)['state'], 'applying')

    def test_preflight_uncertain_push(self):
        self.staging()
        with self.assertRaisesRegex(RuntimeError, 'requires review'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.assertEqual(self.git.call_args.args[1], 'push')
        self.assertEqual(pending.read(self.path_record)['state'], 'applying')
        self.swap.assert_called_once()

    def test_preflight_uncertain_gate(self):
        self.staging('ml')
        self.gate.side_effect = TimeoutError()
        with self.assertRaisesRegex(RuntimeError, 'requires review'):
            main.prepare(cd, self.folder, self.plan, 'fake')
        self.assertEqual(pending.read(self.path_record)['state'], 'applying')
        self.swap.assert_called_once()

    def test_preflight_busy_gate_is_still_deferred(self):
        self.staging('ml')
        self.gate.side_effect = main.policy_checks.Deferred('training active')
        with self.assertRaises(main.policy_checks.Deferred):
            main.prepare(cd, self.folder, self.plan, 'fake')
        cd.audit('batch', 'deferred', reason='training active')
        pending.save(self.root, self.out, self.now)
        self.assertEqual(pending.read(self.path_record)['state'], 'waiting')
        self.assertEqual(self.swap.call_count, 2)

    def test_preflight_replaced_ticket(self):
        self.staging()
        pending.begin(self.root, self.out, self.now, self.plan)
        changed = dict(pending.read(self.path_record), source_build=30)
        pending.atomic_write(self.path_record, changed)
        with self.assertRaisesRegex(ValueError, 'replaced'):
            pending.preflight_failed(self.root, self.out, self.now)
        self.assertEqual(pending.read(self.path_record), changed)

    def test_interrupted_apply_does_not_automatically_replay(self):
        path = self.waiting()
        out = self.load_new()
        pending.prepare(self.root, out, self.now + 300)
        pending.begin(self.root, out, self.now + 300, self.plan)
        self.assertEqual(pending.take(self.root, self.workspace('interrupted'), self.now + 600), 3)
        new = self.workspace('new')
        self.write(new, receipt('backend'))
        self.assertEqual(pending.register(self.root, new, self.now + 601, 22), 3)
        record = pending.read(path)
        self.assertEqual(record['state'], 'applying')
        self.assertEqual(set(record['required']['images']), {'api', 'web'})
        self.audit(out, 'verified')
        with self.assertRaises((ValueError, KeyError)):
            pending.finish(self.root, out, self.now + 601)
        self.assertTrue(path.exists())

    def test_wait_after_change_or_without_final_deferred_cannot_be_saved(self):
        self.register()
        for events in [('started', 'deferred'), ('staging-suspended', 'deferred'),
                       ('lock-retained', 'deferred'), ('failed', 'deferred'), ('deferred', 'error'), ('verified',), ()]:
            self.audit(self.out, *events)
            with self.assertRaisesRegex(ValueError, 'waiting before changes'):
                pending.save(self.root, self.out, self.now)
        self.assertTrue((self.root / pending.PENDING).exists())

    def test_expiry_or_setting_change_replans_without_losing_same_commit(self):
        for index, change in enumerate(('expired', 'settings')):
            path = self.waiting() if index == 0 else self.root / pending.PENDING
            now = self.now + pending.TTL if change == 'expired' else self.now + pending.TTL + 300
            if change == 'settings':
                pending.os.environ['CD_STREAM_RUN_ID'] = 'new-run'
            out = self.workspace(str(index))
            self.assertEqual(pending.take(self.root, out, now), 0)
            self.assertEqual(pending.read(path)['created'], now)
            self.assertIsNone(pending.read(path)['plan_hash'])
            self.assertNotIn('approval', pending.read(path))

    def test_failed_fetch_or_changed_plan_keeps_pending(self):
        path = self.waiting()
        self.remote.side_effect = OSError('temporarily unreachable')
        with self.assertRaises(OSError):
            pending.take(self.root, self.workspace('network'), self.now + 300)
        self.assertTrue(path.exists())
        self.remote.side_effect = None
        out = self.load_new()
        (out / 'plan.json').write_text(json.dumps(dict(self.plan, manual_manifests=['jenkins'])), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'plan changed'):
            pending.prepare(self.root, out, self.now + 300)
        self.assertTrue(path.exists())

    def test_incoming_targets_are_saved_before_dev_lookup(self):
        path = self.waiting()
        self.remote.side_effect = OSError('temporarily unreachable')
        out = self.workspace('incoming')
        self.write(out, receipt('backend', sha='c' * 40))
        with self.assertRaises(OSError):
            pending.register(self.root, out, self.now + 1, 20)
        self.assertEqual(set(pending.read(path)['required']['images']), {'api', 'web'})
        self.remote.side_effect = None
        self.remote.return_value = 'c' * 40
        retry = self.workspace('network-returned')
        self.assertEqual(pending.take(self.root, retry, self.now + 300), 4)
        self.assertEqual(set(pending.read(retry / pending.REBUILD)['published']), {'api'})

    def test_docs_only_dev_requests_rebuild_and_throttles_duplicates(self):
        path = self.waiting()
        self.remote.return_value = 'c' * 40
        out = self.workspace('docs-only')
        self.assertEqual(pending.take(self.root, out, self.now + 300), 4)
        request = pending.read(out / pending.REBUILD)
        self.assertEqual(request, dict(commit='c' * 40, images={'web': ['cart-worker', 'frontend']},
                                       manifests=[], published={}))
        retry = self.workspace('retry')
        def enrich(payload):
            payload['published']['web'] = receipt('frontend', sha='c'*40)['images']['web']['image']

        with patch.object(pending, 'add_published_receipts', side_effect=enrich):
            self.assertEqual(pending.take(self.root, retry, self.now + 600), 4)
        self.assertFalse((retry / pending.REBUILD).exists())
        self.assertEqual(pending.read(path)['candidate']['commit'], SHA)

    def test_new_ci_subset_preserves_union_until_latest_candidate_covers_it(self):
        self.candidate['manifests'] = ['frontend']
        self.write(self.out, self.candidate)
        path = self.waiting()
        head = 'c' * 40
        self.local.return_value = self.remote.return_value = head
        out = self.workspace('backend')
        new = receipt('backend', sha=head)
        self.write(out, new)
        self.assertEqual(pending.register(self.root, out, self.now + 1, 20), 4)
        request = pending.read(out / pending.REBUILD)
        self.assertEqual(request['manifests'], ['frontend'])
        self.assertEqual(set(request['images']), {'api', 'web'})
        self.assertEqual(request['published'], {'api': new['images']['api']['image']})
        self.assertEqual(pending.read(path)['candidate'], self.candidate)
        complete = self.workspace('combined')
        current = receipt('frontend', 'backend', sha=head, manifests=['frontend'])
        self.plan = release.build_plan(current, feedback=False)
        self.write(complete, current)
        self.assertEqual(pending.register(self.root, complete, self.now + 2, 21), 0)
        self.assertEqual(pending.prepare(self.root, complete, self.now + 2), 0)
        self.assertEqual(pending.read(path)['candidate'], current)
        self.assertNotIn('approval', pending.read(path))

    def test_delayed_older_ci_candidate_adds_targets_without_overwriting_newer_candidate(self):
        self.register()
        old = self.workspace('old')
        self.write(old, receipt('backend', sha='b' * 40))
        self.assertEqual(pending.register(self.root, old, self.now + 1, 18), 4)
        record = pending.read(self.root / pending.PENDING)
        self.assertEqual(record['source_build'], 19)
        self.assertEqual(set(record['required']['images']), {'web', 'api'})

    def test_previously_waiting_stream_is_retained_if_policy_holds_it_during_partial_release(self):
        self.candidate = receipt('frontend', 'spark')
        self.plan = release.build_plan(self.candidate, feedback=False, streams=True)
        self.write(self.out, self.candidate)
        path = self.waiting()
        pending.os.environ['CD_STREAM_ENABLED'] = 'false'
        out = self.load_new()
        held = release.build_plan(self.candidate, feedback=False)
        self.plan = held
        self.write(out, self.candidate)
        # Reuse the exact archived candidate bytes, with only the plan recomputed.
        (out / 'candidate.json').write_bytes((self.out / 'candidate.json').read_bytes())
        pending.prepare(self.root, out, self.now + 300)
        pending.begin(self.root, out, self.now + 300, held)
        rows = evidence(held) + [dict(event='release-complete')]
        (out / 'deployment.jsonl').write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')
        entries = pending.success.deployed(self.candidate, held, rows)
        pending.atomic_write(out / 'cd-success.json', pending.success.update(self.root, 'cd', 8, entries))
        pending.finish(self.root, out, self.now + 300)
        record = pending.read(path)
        self.assertEqual(record['state'], 'review')
        self.assertEqual(record['required'], dict(images={'spark-stream': ['delta', 'spark']}, manifests=[]))

    def test_failed_rebuild_request_write_keeps_new_intents(self):
        path = self.waiting()
        self.remote.return_value = 'c' * 40
        out = self.workspace('interrupted-request')
        self.write(out, receipt('backend', sha='c' * 40))
        write = pending.atomic_write

        def fail_request(path, data):
            if path.name == pending.REBUILD:
                raise OSError('workspace interrupted')
            write(path, data)

        with patch.object(pending, 'atomic_write', side_effect=fail_request), self.assertRaises(OSError):
            pending.register(self.root, out, self.now + 1, 20)
        self.assertEqual(set(pending.read(path)['required']['images']), {'api', 'web'})

    def test_dev_advance_between_prepare_and_wait_still_saves_attempt(self):
        path = self.waiting()
        out = self.load_new()
        pending.prepare(self.root, out, self.now + 300)
        self.remote.return_value = 'c' * 40
        self.audit(out, 'deferred')
        pending.save(self.root, out, self.now + 300)
        self.assertEqual(pending.read(path)['attempts'], 2)

    def test_discord_approval_reused_only_for_exact_plan_within_window(self):
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'true'
        self.register()
        self.audit(self.out, 'deferred')
        folder = self.out
        _, binding = pending.discord_approval.load_request(folder)
        timestamp = datetime.fromtimestamp(self.now - 2, timezone.utc).isoformat()
        original = dict(**binding, decision='approve', build='8', time=timestamp,
                        user_id=12345678901234567, guild_id=42, channel_id=43)
        pending.atomic_write(folder / 'discord-approval.json', original)
        pending.save(self.root, folder, self.now)
        out = self.load_new()
        pending.os.environ['BUILD_NUMBER'] = '9'
        pending.prepare(self.root, out, self.now + 300)
        self.assertTrue(pending.restore_approval(out, self.now + 300))
        active = json.loads((out / 'discord-approval.json').read_bytes())
        self.assertEqual((active['build'], active['approved_build'], active['time']), ('9', '8', timestamp))
        self.audit(out, 'deferred')
        pending.save(self.root, out, self.now + 300)
        retry = self.load_new('expired', pending.APPROVAL_TTL)
        pending.prepare(self.root, retry, self.now + pending.APPROVAL_TTL)
        self.assertFalse(pending.restore_approval(retry, self.now + pending.APPROVAL_TTL))
        self.assertFalse((retry / 'discord-approval.json').exists())

    def expire_card(self, folder):
        _, binding = pending.discord_approval.load_request(folder)
        record = dict(binding, decision='expired', build=pending.os.environ['BUILD_NUMBER'])
        pending.atomic_write(folder / 'discord-approval.json', record)
        pending.rejected(self.root, folder, self.now)

    def schedule_retry(self):
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'true'
        self.register()
        self.expire_card(self.out)
        pending.os.environ['BUILD_NUMBER'] = '9'
        out = self.load_new()
        self.assertEqual(pending.prepare(self.root, out, self.now+300), 0)
        return out

    def test_expiry_requests_one_fresh_decision_and_second_expiry_stops(self):
        out = self.schedule_retry()
        self.assertEqual(pending.approval_step(self.root, out, self.now+300), 3)
        self.assertFalse((out / 'discord-approval.json').exists())
        with self.assertRaises(ValueError):
            pending.approval_step(self.root, out, self.now+301)
        self.expire_card(out)
        self.assertEqual(pending.take(self.root, self.workspace('stop'), self.now+600), 3)
        self.assertEqual(pending.register(self.root, self.out, self.now+601, 20), 3)

    def test_retry_approval_survives_a_protected_wait_without_another_request(self):
        out = self.schedule_retry()
        self.assertEqual(pending.approval_step(self.root, out, self.now+300), 3)
        _, binding = pending.discord_approval.load_request(out)
        decision = dict(binding, decision='approve', build='9', user_id=12345678901234567,
                        guild_id=42, channel_id=43, time=datetime.now(timezone.utc).isoformat())
        pending.atomic_write(out / 'discord-approval.json', decision)
        self.audit(out, 'deferred')
        pending.save(self.root, out, self.now+300)
        pending.os.environ['BUILD_NUMBER'] = '10'
        later = self.load_new('protected', 600)
        self.assertEqual(pending.prepare(self.root, later, self.now+600), 0)
        self.assertEqual(pending.approval_step(self.root, later, self.now+600), 0)
        pending.discord_approval.verify(later)
        self.assertEqual(pending.read(later / 'discord-approval.json')['approved_build'], '9')

    def test_interrupted_retry_never_sends_a_third_card(self):
        out = self.schedule_retry()
        pending.approval_step(self.root, out, self.now+300)
        self.assertEqual(pending.take(self.root, self.workspace('after-crash'), self.now+600), 3)
        self.assertEqual(pending.read(self.root / pending.PENDING)['state'], 'review')

    def test_expiry_rechecks_exact_plan_and_settings(self):
        out = self.schedule_retry()
        path = out / 'plan.json'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaises(ValueError):
            pending.approval_step(self.root, out, self.now+300)
        pending.os.environ['CD_DISCORD_CHANNEL_ID'] = '44'
        self.assertEqual(pending.take(self.root, self.workspace('settings'), self.now+600), 3)

    def test_manual_redeploy_not_queued_and_rejected_approval_does_not_save(self):
        self.write(self.out, dict(self.candidate, redeploy={'target': 'frontend'}))
        with self.assertRaisesRegex(ValueError, 'Invalid automatic'):
            pending.register(self.root, self.out, self.now, 19)
        self.write(self.out, self.candidate)
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'true'
        self.register()
        self.audit(self.out, 'deferred')
        _, binding = pending.discord_approval.load_request(self.out)
        pending.atomic_write(self.out / 'discord-approval.json', dict(**binding, decision='reject', build='8'))
        with self.assertRaisesRegex(ValueError, 'approval'):
            pending.save(self.root, self.out, self.now)
        stored = self.root / pending.PENDING
        pending.atomic_write(stored, dict(pending.read(stored), approval={'old': True}))
        pending.rejected(self.root, self.out, self.now)
        self.assertNotIn('approval', pending.read(stored))
        self.assertEqual(pending.read(self.root / pending.PENDING)['state'], 'review')
        self.assertEqual(pending.take(self.root, self.workspace('rejected'), self.now + 300), 3)
        self.assertEqual(pending.register(self.root, self.out, self.now+301, 20), 3)

    def test_dag_ledger_catchup(self):
        from test_release import ci
        ledger = pending.success
        ci_root = self.workspace('ci')
        self.enterContext(patch.object(pending, 'CI_ROOT', ci_root))
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_DISCORD_APPROVAL_ENABLED='true',
                                  CD_SPARK_PROFILE='spark-nov-full')
        policy = main.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'airflow'}))
        hashes = ledger.dag_bundle.hashes(release.K8S / 'airflow/dags')
        candidate = dict(self.candidate, images={}, dags=hashes, checks=['airflow'],
                         manifests=['airflow'], gitops_revision='b'*40)
        self.plan = release.build_plan(candidate, feedback=False)
        self.write(self.out, candidate)
        events = [dict(event='candidate', revision=SHA),
                  dict(app='airflow', event='dag-projection', hashes=hashes),
                  dict(app='airflow', event='verified', state={}), dict(event='release-complete')]
        (self.out/'deployment.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf8')
        with patch.object(ledger, 'OUT', self.out), patch.object(ledger, 'require_mount'):
            with patch.object(ledger, 'ROOT', ci_root), patch('sys.argv', ['success.py', 'ci']):
                ledger.main()
            self.assertEqual(pending.read(self.out/'ci-success.json')['dags']['hashes'], hashes)
            self.local.return_value = self.remote.return_value = 'f'*40
            with patch.object(Path, 'read_text', return_value=f'1 0 0:1 / {ci_root} ro'):
                self.assertEqual(pending.take(self.root, self.out, self.now), 4)
                self.assertEqual(pending.take(self.root, self.workspace('later'), self.now + 1), 3)
            self.assertEqual(ci.read_carry(self.out/pending.REBUILD),
                             dict(commit='f'*40, images={}, manifests=['airflow'], published={}))
            self.local.return_value = self.remote.return_value = SHA
            with patch.object(ledger, 'ROOT', self.root), patch('sys.argv', ['success.py', 'cd']):
                ledger.main()
            saved = pending.read(self.out/'cd-success.json')
            self.assertEqual(saved['services'], {})
            self.assertEqual(saved['dags']['hashes'], hashes)
            self.assertEqual(ledger.undeployed(ci_root, self.root, SHA, set())['manifests'], [])
            path = self.root/pending.PENDING
            record = dict(candidate=candidate, state='applying')
            pending.atomic_write(path, record)
            with patch.object(pending, 'active', return_value=record):
                pending.os.environ['BUILD_NUMBER'] = '9'
                with self.assertRaisesRegex(ValueError, 'persisted'):
                    pending.finish(self.root, self.out, self.now)
                self.assertTrue(path.exists())
                pending.os.environ['BUILD_NUMBER'] = '8'
                pending.finish(self.root, self.out, self.now)
                self.assertFalse(path.exists())

    def test_ledger_catchup(self):
        from test_release import ci
        ci_root = self.path / 'ci'
        ci_root.mkdir()
        self.enterContext(patch.object(pending, 'CI_ROOT', ci_root))
        self.enterContext(patch.object(Path, 'read_text', return_value=f'1 0 0:1 / {ci_root} ro,relatime'))
        pending.os.environ.update(CD_GITOPS_ENABLED='true', CD_DISCORD_APPROVAL_ENABLED='true',
                                  CD_SPARK_PROFILE='spark-nov-full')
        rows = pending.success.published(self.candidate)
        pending.success.update(ci_root, 'ci', 10, rows)
        pending.success.update(self.root, 'cd', 11, {'frontend': rows['frontend']})
        before = (ci_root / 'success.json').read_bytes()
        deployed = (self.root / 'success.json').read_bytes()
        held = self.workspace('before-cutover')
        self.assertEqual(pending.take(self.root, held, self.now), 3)
        self.assertFalse((held / pending.REBUILD).exists())
        policy = main.deployment_policy
        self.enterContext(patch.object(policy, 'CUTOVER_APPS', policy.CUTOVER_APPS | {'cart-worker'}))
        first = self.workspace('timer')
        self.assertEqual(pending.take(self.root, first, self.now), 4)
        carry = ci.read_carry(first / pending.REBUILD)
        self.assertEqual(carry['images'], {'web': ['cart-worker']})
        self.assertEqual(carry['published'], {'web': rows['cart-worker']['image']})
        self.assertFalse((first / 'candidate.json').exists())
        self.assertFalse((self.root / pending.PENDING).exists())
        self.assertEqual(before, (ci_root / 'success.json').read_bytes())
        self.assertEqual(deployed, (self.root / 'success.json').read_bytes())
        self.assertEqual(pending.take(self.root, self.workspace('repeat'), self.now + 300), 3)
        self.assertEqual(pending.take(self.root, self.workspace('retry'), self.now + 901), 4)
        self.local.return_value = self.remote.return_value = 'f'*40
        other = self.workspace('new')
        self.assertEqual(pending.take(self.root, other, self.now + 902), 4)
        newer = ci.read_carry(other / pending.REBUILD)
        self.assertFalse(newer['published'])
        with patch.object(Path, 'read_text', return_value=f'1 0 0:1 / {ci_root} rw'):
            with self.assertRaisesRegex(ValueError, 'read-only'):
                pending.take(self.root, other, self.now + 903)
        pending.os.environ['CD_DISCORD_APPROVAL_ENABLED'] = 'false'
        self.assertEqual(pending.take(self.root, other, self.now + 904), 3)

    def test_ledger_preserves_manual_review(self):
        self.register()
        path = self.root / pending.PENDING
        pending.atomic_write(path, dict(pending.read(path), state='review'))
        with patch.object(pending, 'collect_missing', side_effect=AssertionError('must not scan')):
            self.assertEqual(pending.take(self.root, self.out, self.now), 3)
        self.assertEqual(pending.read(path)['state'], 'review')

    def test_jenkins_only_rechecks_persisted_candidates_with_timer(self):
        script = (ARGO / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertIn("&& env.CD_RECHECK_ENABLED == 'true' ? 'H/5 * * * *' : ''", script)
        self.assertIn("beforeAgent true", script)
        self.assertLess(script.index('test -f /var/lib/team5-success/pending-cd.json'), script.index('checkout scm'))
        self.assertIn("TimerTrigger$TimerTriggerCause", script)
        self.assertIn("if (!autoRecheck || params.REDEPLOY_SERVICE || params.CANDIDATE_JSON)", script)
        self.assertLess(script.index("pending + ' take'"), script.index("pending_cd.py approval"))
        self.assertLess(script.index("pending_cd.py verify"), script.index("argocd-deploy"))
        self.assertLess(script.index("status == 75"), script.index("pending_cd.py save"))
        self.assertLess(script.index("pending_cd.py save"), script.index("success.py cd"))
