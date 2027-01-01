"""Local-only regression tests for CD selection, guard protocol and audit evidence."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from test_release import SHA
import configmap_guard
import gitops_main
import notify_cd
import probe_policy
import recovery_review
import rollout


class Guard(TestCase):
    def setUp(self):
        self.rs = 'frontend-57967cb459'
        self.name = self.rs + '-soak02'
        self.objects = {}
        for kind, name, parent, owner in [
            ('pod', self.name, 'ReplicaSet', self.rs),
            ('replicaset', self.rs, 'Deployment', 'frontend'),
            ('deployment', 'frontend', None, None),
        ]:
            refs = [dict(kind=parent, controller=True, apiVersion='apps/v1', name=owner, uid='id-' + owner)] if owner else []
            self.objects[kind, name] = dict(metadata=dict(name=name, labels=dict(app='frontend'),
                uid='id-' + name, namespace='default', ownerReferences=refs),
                status=dict(phase='Running'), spec=dict(containers=[dict(name='django')]))

    def validate(self):
        probe_policy.owned_pod(lambda *args: self.objects[args], self.name, 'frontend', 'django')

    def test_long_suffix_and_owner_chain(self):
        self.validate()
        for item in self.objects.values():
            with self.subTest(name=item['metadata']['name']), patch.dict(item['metadata'], deletionTimestamp='now'):
                with self.assertRaises(ValueError):
                    self.validate()

    def test_wrong_controller_and_namespace(self):
        meta = self.objects['pod', self.name]['metadata']
        for changes in [dict(uid='other'), dict(controller=False), dict(kind='Job')]:
            with patch.dict(meta['ownerReferences'][0], changes), self.assertRaises(ValueError):
                self.validate()
        with patch.dict(meta, namespace='other'), self.assertRaises(ValueError):
            self.validate()

    def test_template_exact_key_set(self):
        fmt = 'go-template={{range $k,$v := .data}}{{if or (eq $k "B") (eq $k "A")}}{{printf "%q:%q," $k $v}}{{end}}{{end}}'
        allowed = [['A', 'B']]
        self.assertTrue(probe_policy.exact_template(fmt, allowed))
        for bad in [fmt + '{{.}}', fmt.replace('"A"', '"B"'), fmt.replace('"B"', '"OTHER"')]:
            self.assertFalse(probe_policy.exact_template(bad, allowed))
        self.assertFalse(probe_policy.same_fields(['A'], allowed[0]))

    def test_unknown_dispatcher_stops(self):
        with self.assertRaises(ValueError):
            probe_policy.render_guard('unexpected', {})

    def test_probe_validation_does_not_exec(self):
        name = self.name.replace('frontend-', 'backend-')
        pod = dict(metadata=dict(name=name), status=dict(phase='Running'))
        with patch.object(rollout, 'get', side_effect=[dict(items=[self.objects['pod', self.name]]),
                                                       dict(items=[pod]), dict(items=[pod])]), \
                patch.object(rollout, 'remote', return_value='accepted') as remote:
            rollout.validate_probe('frontend')
            remote.assert_called_once()
            self.assertEqual(remote.call_args.args, ('team5-probe-check', 'frontend', self.name, 'django'))
            remote.reset_mock()
            rollout.validate_probe('backend')
            remote.assert_called_once()
            self.assertEqual(remote.call_args.args, ('team5-probe-check', 'backend', name, 'fastapi'))
            remote.return_value = 'unexpected'
            with self.assertRaises(RuntimeError):
                rollout.validate_probe('backend')

    def test_reviewed_upgrade_rejects_unrelated_code_changes(self):
        old = dict.fromkeys(probe_policy.PROBES, 'b' * 64)
        new = dict.fromkeys(probe_policy.PROBES, 'c' * 64)
        template = '        approved_hash = {}.get(file)\n'
        digest = probe_policy.hashlib.sha256(template.encode()).hexdigest()
        installed = template.replace('{}', repr(old))
        with patch.object(probe_policy, 'TEMPLATE', digest):
            self.assertEqual(probe_policy.render_guard(installed, new), template.replace('{}', repr(new)))
            with self.assertRaises(ValueError):
                probe_policy.render_guard(installed + 'changed', new)

    def test_configmap_chunks(self):
        cd = Mock()
        cd.kube.return_value = '{"kind":"List","items":[]}'
        names = {'map-' + str(i) for i in range(161)}
        self.assertEqual(configmap_guard.lookup(cd, names), {})
        self.assertEqual([len(c.args[2:-3]) for c in cd.kube.call_args_list], [80, 80, 1])
        self.assertEqual(set(configmap_guard.unavailable({}, dict.fromkeys(names, set()))), names)


def failure(code):
    return rollout.RemoteFailure(SimpleNamespace(returncode=code, stderr='GitOps SSH request denied or failed SECRET'))


class Release(TestCase):
    def test_retry_only_transport(self):
        for code, count in [(1, 1), (255, 3)]:
            with patch.object(rollout, 'inspect_app', side_effect=failure(code)) as inspect, \
                    patch.object(rollout, 'audit') as audit, patch.object(rollout.time, 'sleep') as delay:
                with self.assertRaises(rollout.RemoteFailure):
                    rollout.verify('backend', {})
                self.assertEqual(inspect.call_count, count)
                self.assertEqual(delay.call_count, count - 1)
                self.assertNotIn('SECRET', str(audit.call_args_list))

    def test_protocol_transport_recovers_once(self):
        with patch.object(rollout, 'check_probe_targets', side_effect=[failure(255), None]) as check, \
                patch.object(rollout, 'audit'), patch.object(rollout.time, 'sleep'):
            rollout.validate_probe('frontend')
            self.assertEqual(check.call_count, 2)

    def test_no_retry_for_probe_denial(self):
        with patch.object(rollout, 'check_probe_targets', side_effect=failure(1)) as check, \
                patch.object(rollout, 'audit'), self.assertRaises(rollout.RemoteFailure):
            rollout.validate_probe('frontend')
        self.assertEqual(check.call_count, 1)

    def test_isolated_probe_failure(self):
        cd = Mock()
        apps = {n: dict(action='sync', images={n: 'test'}) for n in ('frontend', 'backend')}
        plan = dict(commit=SHA, gitops_revision='b'*40, applications=apps)
        facts = dict(rolling_safe=True, two_ready=True, config_env_clear=True, surge_capacity=True)
        for code, result in [(1, 'BLOCK'), (255, 'WAIT')]:
            with patch.object(gitops_main, 'check_app'), patch.object(gitops_main.policy_checks, 'observe',
                    return_value=dict.fromkeys(apps, facts)):
                cd.validate_probe.side_effect = [failure(code), None]
                ready = gitops_main.select_ready(cd, plan, apps)
                self.assertEqual(set(ready), {'backend'})
                self.assertEqual(cd.audit.call_args.kwargs['held'], {'frontend': result})
                self.assertEqual(len(plan['applications']), 2)

    def test_prior_success_does_not_approve_new_pair(self):
        image = 'seonghyeonjo2/final-project:mlflow-sha-1234567@sha256:' + 'a'*64
        apps = dict(mlflow=dict(action='sync', images=dict(mlflow=image)))
        plan = dict(commit=SHA, gitops_revision='b'*40, applications=apps)
        with TemporaryDirectory() as folder, patch.dict(os.environ, CD_RECOVERY_PAIRS='{}'):
            root = Path(folder)
            self.assertEqual(recovery_review.review(plan, root)['services']['mlflow']['missing'], ['mlflow'])
            record = dict(commit='c'*40, build=3, image=image, digest=image.split('@')[1])
            path = root/'success.json'
            path.write_text(json.dumps(dict(schema=1, phase='cd', services=dict(mlflow=record))))
            prior = path.read_bytes()
            row = recovery_review.review(plan, root)['services']['mlflow']
            self.assertFalse(row['approved_pair'])
            self.assertEqual(row['previous']['mlflow']['build'], 3)
            os.environ['CD_RECOVERY_PAIRS'] = json.dumps(dict(mlflow=row['requested_pair']))
            self.assertTrue(recovery_review.review(plan, root)['services']['mlflow']['approved_pair'])
            self.assertEqual(prior, path.read_bytes())

    def test_redacted_reason(self):
        events = [dict(event='service-held', app='frontend', reason='ssh-transport'),
                  dict(event='error', reason='SECRET')]
        reasons = notify_cd.outcomes(dict(applications={'frontend': {}}), events)[-1]
        self.assertEqual(reasons, {notify_cd.REASONS['ssh-transport']})
