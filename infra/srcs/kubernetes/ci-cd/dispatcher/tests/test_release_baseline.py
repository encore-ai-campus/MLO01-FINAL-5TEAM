"""Exercise both stages with synthetic Kubernetes replies and no running services."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'argocd'))
import gitops_main as main
import rollout as cd

IMAGE = 'example/service@sha256:' + '1' * 64
MAPS = {'current': {'settings': 'checksum'}, 'protected': {}}
MODELS = {'rec_model': ['v1', 'a' * 64], 'conversion_model': ['v2', 'b' * 64], 'prediction': 'ci-only'}


def workload(app):
    spec = {'containers': [{'name': 'django' if app == 'frontend' else cd.CHECK[app], 'image': IMAGE}]}
    if app == 'frontend':
        spec['containers'].append({'name': 'nginx', 'image': IMAGE})
        spec['initContainers'] = [{'name': 'copy-static', 'image': IMAGE}]
    counts = dict(observedGeneration=1, updatedReplicas=2, availableReplicas=2, readyReplicas=2)
    deploy = dict(metadata=dict(name=app, generation=1), status=counts,
                  spec=dict(replicas=2, selector=dict(matchLabels={'app': app}), template=dict(spec=spec)))
    status = dict(phase='Running', conditions=[dict(type='Ready', status='True')],
                  containerStatuses=[dict(name=c['name'], imageID=IMAGE, ready=True) for c in spec['containers']])
    if app == 'frontend':
        status['initContainerStatuses'] = [dict(name='copy-static', imageID=IMAGE,
                                                state={'terminated': {'exitCode': 0}})]
    pods = {'items': [dict(metadata=dict(name=str(i)), spec=spec, status=status) for i in range(2)]}
    return {'deployment': deploy, 'pods': pods}


class ReleaseBaseline(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(cd.time, 'sleep'))
        self.enterContext(patch.object(cd, 'audit'))
        self.enterContext(patch.object(main, 'check_app', return_value='uid'))
        self.enterContext(patch.object(main.operator_cd, 'legacy_guard'))
        self.maps = self.enterContext(patch.object(cd.configmap_guard, 'check', return_value=MAPS))
        self.exec = self.enterContext(patch.object(cd, 'kube', side_effect=AssertionError('old endpoint down')))

    def prepare(self, app):
        self.live = workload(app)
        self.enterContext(patch.object(cd, 'get', side_effect=lambda kind, *args: self.live[kind]))
        pod = self.live['pods']['items'][0]
        self.images = {c['name']: c['image'] for c in cd.containers(pod['spec'])}
        self.enterContext(patch.object(cd, 'rendered_images', return_value=self.images))
        self.apps = {app: {'images': {app: IMAGE}}}
        baseline = main.capture_baseline(cd, Path('.'), self.apps, 'a'*40, set())
        self.exec.assert_not_called()
        self.assertEqual(baseline[0][app], {app: self.images, 'configmaps': {app: MAPS}})
        return baseline

    def test_web_checks_start_only_after_release_and_again_after_recovery(self):
        baseline = self.prepare('frontend')
        self.exec.side_effect = None
        self.exec.return_value = json.dumps(dict(payment_schema='verified', catalog=True, detail=True, css=True))
        for images in ({'frontend': IMAGE}, {}):
            self.apps['frontend']['images'] = images
            state = dict(main.verified_states(cd, Path('.'), self.apps, 'b'*40, baseline))
            self.assertEqual(state['frontend'], baseline[0]['frontend'])
            self.assertEqual(self.maps.call_args.args[-1], MAPS)
        prior = baseline[0]['frontend']
        self.assertEqual(cd.verify('frontend', {}, prior), prior)
        self.assertEqual(self.exec.call_count, 6)

    def test_web_timeout_triggers_one_restore_and_checks_old_pods(self):
        import service_probe
        baseline = self.prepare('frontend')
        context = main.Promotion(Path('.'), Path('.'), 'fake', self.apps, {'gitops_revision': 'a'*40}, 'b'*40)
        calls = []

        def run_probe(*args, **kwargs):
            if not calls:
                calls.append('new')
                service_probe.frontend()
            calls.append('old')
            return json.dumps(dict(payment_schema='verified', catalog=True, detail=True, css=True))

        def restore(*args):
            cd.verify('frontend', {}, baseline.prior['frontend'])

        self.exec.side_effect = run_probe
        with patch.object(service_probe, 'request', side_effect=TimeoutError()) as http, \
                patch.object(main, 'restore', side_effect=restore) as rollback, self.assertRaises(main.Recovered):
            main.verify_promotion(cd, context, baseline, (None, None), False)
        self.assertEqual(http.call_count, 4)
        rollback.assert_called_once()
        self.assertEqual(calls, ['new', 'old', 'old'])

    def test_payment_evidence_required_on_every_web_pod(self):
        self.prepare('frontend')
        self.exec.side_effect = [json.dumps(dict(payment_schema='verified')), '{}']
        with self.assertRaisesRegex(RuntimeError, 'payment schema'):
            cd.verify('frontend', {'frontend': IMAGE})

    def test_api_readiness_wait_then_both_pods_agree(self):
        baseline = self.prepare('backend')
        self.maps.side_effect = [cd.RolloutPending('pod not ready'), MAPS]
        self.exec.side_effect = [json.dumps(MODELS), json.dumps(MODELS)]
        states = dict(main.verified_states(cd, Path('.'), self.apps, 'b'*40, baseline))
        self.assertEqual(states['backend']['models'], MODELS)
        self.assertEqual(self.exec.call_count, 2)

    def test_lost_reply_never_replays_the_whole_probe(self):
        baseline = self.prepare('backend')
        self.exec.side_effect = [json.dumps(MODELS), TimeoutError()]
        with self.assertRaises(cd.ProbeExecutionError):
            dict(main.verified_states(cd, Path('.'), self.apps, 'b'*40, baseline))
        self.assertEqual(self.exec.call_count, 2)

    def test_ssh_disconnect_during_recovery_is_not_replayed(self):
        prior = self.prepare('backend')[0]['backend']
        self.exec.side_effect = cd.RemoteFailure(cd.subprocess.CompletedProcess([], 255))
        with self.assertRaises(cd.ProbeExecutionError):
            cd.verify('backend', {}, prior)
        self.exec.assert_called_once()

    def test_state_read_can_retry_without_repeating_the_probe(self):
        self.prepare('frontend')
        self.maps.side_effect = [cd.RemoteFailure(cd.subprocess.CompletedProcess([], 255)), MAPS]
        self.assertEqual(cd.capture_recovery('frontend')['frontend'], self.images)
        self.exec.assert_not_called()

    def test_api_inconsistent_models_block_rollout_and_recovery(self):
        baseline = self.prepare('backend')
        changed = dict(MODELS, rec_model=['v1', 'c' * 64])
        self.exec.side_effect = [json.dumps(MODELS), json.dumps(changed)] * 2
        with self.assertRaisesRegex(RuntimeError, 'model mismatch'):
            dict(main.verified_states(cd, Path('.'), self.apps, 'b'*40, baseline))
        with self.assertRaisesRegex(RuntimeError, 'model mismatch'):
            cd.verify('backend', {}, baseline[0]['backend'])
        self.assertEqual(self.exec.call_count, 4)

    def test_recovery_rechecks_function_and_configmaps(self):
        prior = self.prepare('backend')[0]['backend']
        self.exec.side_effect = None
        self.exec.return_value = json.dumps(MODELS)
        self.assertEqual(cd.verify('backend', {}, prior), prior)
        self.assertEqual(self.exec.call_count, 2)
        self.maps.return_value = dict(MAPS, current={})
        with self.assertRaisesRegex(RuntimeError, 'recovery differs'):
            cd.verify('backend', {}, prior)

    def test_legacy_model_evidence_still_compared(self):
        baseline = self.prepare('backend')
        baseline[0]['backend']['models'] = dict(MODELS, conversion_model=['old', 'c' * 64])
        self.exec.side_effect = None
        self.exec.return_value = json.dumps(MODELS)
        with self.assertRaisesRegex(RuntimeError, 'unplanned backend model change'):
            dict(main.verified_states(cd, Path('.'), self.apps, 'b'*40, baseline))

    def test_digest_and_configmap_guards_still_block_capture(self):
        self.prepare('backend')
        self.maps.side_effect = RuntimeError('missing configmap')
        with self.assertRaisesRegex(RuntimeError, 'missing configmap'):
            cd.capture_recovery('backend')
        self.maps.side_effect = None
        self.live['pods']['items'][0]['status']['containerStatuses'][0]['imageID'] = 'wrong'
        with self.assertRaisesRegex(RuntimeError, 'runtime digest mismatch'):
            cd.capture_recovery('backend')
        self.exec.assert_not_called()

    def test_worker_keeps_operational_probe_without_payment_schema(self):
        facts = [{'drain': True, 'overdue': False}]
        with patch.object(cd, 'inspect_deploy', return_value=({}, facts, MAPS)) as inspect:
            prior = cd.capture_recovery('cart-worker')
            cd.verify('cart-worker', {'cart-worker': IMAGE}, baseline=prior)
            cd.verify('cart-worker', {}, prior)
            self.assertEqual(inspect.call_count, 3)
            self.assertIn('cart-worker', cd.CHECK)
            self.assertTrue(all(c.kwargs.get('probe', True) for c in inspect.call_args_list))
