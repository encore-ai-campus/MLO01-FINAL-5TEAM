"""GitOps service isolation, receipts and restricted probes. No network."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import os
import tempfile

from test_release import receipt, release, SHA
from test_success import evidence
import activity_probe
import gitops_main as main
import pending_cd
import prepare_probe_bundle as bundle
import rollout
import stream_probe
import success

BASE = 'b' * 40
WEB = dict(rolling_safe=True, two_ready=True, config_env_clear=True, surge_capacity=True)


class Isolation(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, dict(CD_GITOPS_ENABLED='true', CD_STREAM_ENABLED='true',
            CD_GITOPS_IMAGE_APPS='frontend,backend,cart-worker,replay,day-close,redis-consumer,feedback-bronze-1216')))
        self.cd = Mock()
        self.cd.require_recovery = rollout.require_recovery
        self.rows = [dict(event='candidate', revision=SHA)]
        self.cd.audit.side_effect = lambda app, event, **data: self.rows.append(dict(app=app, event=event, **data))
        self.check = self.enterContext(patch.object(main, 'check_app'))
        self.observe = self.enterContext(patch.object(main.policy_checks, 'observe'))
        self.observe.return_value = dict(frontend=WEB, backend=WEB)

    def test_build_32(self):
        names = os.environ['CD_GITOPS_IMAGE_APPS'].split(',')
        apps = {n: dict(action='guarded' if n in release.PENDING else 'sync', images={n: 'image'}) for n in names}
        plan = dict(commit=SHA, gitops_revision=BASE, applications=apps)
        ready = main.select_ready(self.cd, plan, apps)
        self.assertEqual(set(ready), {'frontend', 'backend'})
        self.assertEqual(len(self.rows[-1]['held']), 5)
        self.assertEqual(len(plan['applications']), 7)
        self.assertEqual(self.rows[-1]['plan_hash'], pending_cd.digest(plan))

    def test_recovery_pair_holds_only_unapproved_service(self):
        apps = {'frontend': dict(action='sync', images={'frontend': 'web'}),
                'feedback-bronze-1216': dict(action='guarded', images={'feedback-bronze-1216': 'feedback'})}
        plan = dict(commit=SHA, gitops_revision=BASE, applications=apps)
        rule = main.deployment_policy.STREAM
        self.observe.return_value.update({
            'feedback-bronze-1216': dict.fromkeys(rule.required + rule.wait_for, True),
            'lock/airflow': dict(tasks_idle=True, training_idle=True),
            'lock/redis': dict(redis_idle=True), 'lock/pipeline': dict(pipeline_idle=True)})
        with patch.dict(os.environ, CD_RECOVERY_PAIRS='{}'):
            self.assertEqual(set(main.select_ready(self.cd, plan, apps)), {'frontend'})
        self.assertEqual(self.rows[-2]['reason'], 'recovery-pair')

    def test_shared_image_partial_receipt(self):
        candidate = dict(receipt('frontend'), gitops_revision=BASE)
        plan = release.build_plan(candidate, feedback=False)
        apps = {k: plan['applications'][k] for k in ('frontend', 'cart-worker')}
        ready = main.select_ready(self.cd, plan, apps)
        self.rows.extend(evidence(dict(plan, applications=ready))[1:])
        self.rows.append(dict(event='release-complete'))
        self.assertEqual(set(success.deployed(candidate, plan, self.rows)), {'frontend'})
        record = dict(candidate=candidate, approval={'old': True})
        scoped = success.effective_plan(plan, self.rows)
        pending_cd.remember_held(record, scoped, self.rows)
        self.assertEqual(record['state'], 'review')
        self.assertNotIn('approval', record)
        self.assertEqual(record['required']['images'], {'web': ['cart-worker']})
        for bad in (self.rows[:-1], self.rows[:-2] + self.rows[-1:],
                    self.rows[:-1] + [dict(event='started', app='cart-worker'), self.rows[-1]]):
            with self.assertRaises(ValueError):
                success.deployed(candidate, plan, bad)

    def test_wait_and_block(self):
        apps = {n: dict(action='sync', images={n: 'web'}) for n in ('frontend', 'backend')}
        plan = dict(commit=SHA, gitops_revision=BASE, applications=apps)
        self.observe.return_value = dict.fromkeys(apps, dict(WEB, surge_capacity=False))
        with self.assertRaises(main.policy_checks.Deferred):
            main.select_ready(self.cd, plan, apps)
        self.observe.return_value = {}
        with self.assertRaisesRegex(RuntimeError, 'no eligible'):
            main.select_ready(self.cd, plan, apps)
        self.check.assert_not_called()

    def test_argo_wait_is_local(self):
        apps = {n: dict(action='sync', images={n: 'web'}) for n in ('frontend', 'backend')}
        self.check.side_effect = [main.policy_checks.Deferred('busy'), 'ok']
        plan = dict(commit=SHA, gitops_revision=BASE, applications=apps)
        self.assertEqual(set(main.select_ready(self.cd, plan, apps)), {'backend'})
        self.assertEqual(self.rows[-1]['held'], {'frontend': 'WAIT'})


    def test_scoped_recovery_and_final_receipt(self):
        candidate = dict(receipt('frontend'), gitops_revision=BASE)
        plan = release.build_plan(candidate, feedback=False)
        apps = plan['applications']
        final = 'e' * 40
        self.rows.extend(dict(app=a, event='started') for a in apps)
        state = evidence(plan)[1]['state']
        with patch.object(main, 'verified_states', side_effect=[{'frontend': state}, RuntimeError('bad')]):
            failed = main.verify_units(self.cd, None, apps, SHA, None)
        self.assertEqual(set(failed), {'cart-worker'})
        self.rows.append(dict(app='cart-worker', event='restored', revision=final))
        self.rows.append(dict(app='frontend', event='verified', state=state, gitops=final))
        self.rows.append(dict(event='service-recovery', restored=['cart-worker'], kept=['frontend'], gitops=final))
        self.rows.append(dict(event='release-complete', gitops=final))
        self.assertEqual(set(success.deployed(candidate, plan, self.rows)), {'frontend'})
        self.rows[-2]['gitops'] = BASE
        with self.assertRaises(ValueError):
            success.deployed(candidate, plan, self.rows)

    def test_recovery_only_changes_failed_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main.git(root, 'init')
            revisions = []
            for value in ('old', 'new'):
                for app in ('frontend', 'backend'):
                    folder = root / 'apps' / app
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / 'image').write_text(value)
                main.git(root, 'add', 'apps')
                main.git(root, '-c', 'user.name=test', '-c', 'user.email=t@example.org', 'commit', '-m', value)
                revisions.append(main.git(root, 'rev-parse', 'HEAD'))
            fixed = main.revert_commit(root, *revisions, subset={'backend'})
            self.assertEqual(main.git(root, 'show', fixed + ':apps/frontend/image'), 'new')
            self.assertEqual(main.git(root, 'show', fixed + ':apps/backend/image'), 'old')


class ProbeTests(TestCase):
    def test_feedback_root_is_pinned(self):
        field = dict(name='DATA06_CHECKPOINT_ROOT', value=bundle.FEEDBACK_ROOT)
        container = dict(name='feedback', env=[field])
        obj = dict(spec=dict(template=dict(spec=dict(containers=[container]))))
        get = Mock(return_value=obj)
        env = dict(get=get, require=self.assertTrue, c='feedback', dep='feedback-bronze-1216')
        code = 'def root(app):\n' + bundle.checkpoint_guard(bundle.OLD_ROOT) + '\n    return root'
        exec(code, env)
        root = env['root']
        self.assertEqual(root(env['dep']), bundle.FEEDBACK_ROOT)
        get.assert_called_once_with('deployment', env['dep'])
        for fields in ([], [field, field], [dict(field, value='s3a://other')], [dict(field, valueFrom={})]):
            container['env'] = fields
            with self.assertRaises((AssertionError, ValueError)):
                root(env['dep'])
        get.return_value = dict(data=dict(DATA06_CHECKPOINT_ROOT='s3a://delta/'))
        self.assertEqual(root('delta'), 's3a://delta')
        get.assert_called_with('configmap', 'delta-storage')
        with self.assertRaises(ValueError):
            bundle.checkpoint_guard(bundle.OLD_ROOT * 2)

    def test_training_image_receipt_from_rollout(self):
        candidate = receipt('ml')
        plan = release.build_plan(candidate, feedback=False)
        rows = evidence(plan)
        state = rows[1]['state']
        state['training'] = state['training']['worker']
        self.assertEqual(success.deployed(candidate, plan, rows)['airflow-worker-release']['image'],
                         state['training'])

    def test_watcher_uses_consumer_digest_without_init(self):
        image = 'test@sha256:' + 'c' * 64
        desired = {'redis-consumer': image, 'provide-prometheus-client': 'other'}
        pod = dict(containers=[dict(name='watcher', image=image)])
        spec = dict(template=dict(spec=pod))
        args = ('redis-recovery-watcher', 'redis-consumer', spec, None, desired)
        self.assertEqual(rollout.deployment_images(*args)[0], {'watcher': image})
        desired['redis-consumer'] = 'changed'
        with self.assertRaises(RuntimeError):
            rollout.deployment_images(*args)

    def test_bridge_only_reads_reviewed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in bundle.DEV:
                (folder / name).write_text('not approved')
            with self.assertRaises(ValueError):
                bundle.reviewed_dev(folder)
            self.assertIn('sha256(script.encode())', bundle.BRIDGE)
            self.assertNotIn('return body', bundle.BRIDGE)

    def test_fixed_files(self):
        with self.assertRaises(ValueError):
            bundle.render(bundle.MARK)
        self.assertIn("trusted('stream_probe.py')", bundle.FILES)
        self.assertIn('validate_pod', bundle.FILES)

    def test_feedback_hadoop_budget(self):
        uri = 's3a://bucket/feedback/feedback-bronze-1216/checkpoint'
        with patch.object(stream_probe.subprocess, 'run') as run:
            stream_probe.hadoop('-ls', uri + '/commits')
            run.return_value.stdout = 'v1\n{}\n{"rec_feedback":{"0":1}}'
            with patch.object(activity_probe.re, 'findall', return_value=['1']):
                activity_probe.spark_offsets(uri, 1)
            self.assertEqual(len(run.call_args_list), 3)
            for call in run.call_args_list:
                self.assertIn('-Xmx256m', call.args[0])
                self.assertEqual(call.kwargs['timeout'], 85)
            stream_probe.hadoop('-ls', 's3a://bucket/split/run/delta-checkpoint/commits')
            self.assertIn('-Xmx96m', run.call_args.args[0])

    def test_remote_diagnostic_redaction(self):
        error = rollout.RemoteFailure(SimpleNamespace(returncode=1, stderr='GitOps SSH request denied or failed SECRET'))
        self.assertEqual(str(error), 'ssh-denied-or-probe-failed')
        self.assertEqual(rollout.RemoteFailure(SimpleNamespace(returncode=255)).category, 'ssh-transport')
