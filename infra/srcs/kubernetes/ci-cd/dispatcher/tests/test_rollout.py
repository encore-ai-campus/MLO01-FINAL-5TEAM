"""No network. Synthetic application history, health, admission and rollback failures."""
import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

CI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CI / 'argocd'))
import rollout as cd
import release_lock


def batch(*apps):
    return {'applications': {app: {'action': 'sync', 'images': {}} for app in apps}}
import service_probe as probe
import release


def module(file):
    spec = importlib.util.spec_from_file_location('launcher', file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


class Release(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cd, 'REPORT', self.root / 'journal.jsonl'))
        self.shell = self.enterContext(patch.object(subprocess, 'run'))
        self.remote = self.enterContext(patch.object(cd, 'remote', side_effect=AssertionError('SSH disabled')))
        self.enterContext(patch.object(cd.time, 'sleep'))

    def test_snapshot_matches_source_and_blocks_missing_baseline(self):
        source = {'path': 'frontend'}
        history = {'source': source, 'revision': 'a'*40}
        current = dict(metadata=dict(uid='u'), status={'history': [history]},
                       spec=dict(source=source, destination={}))
        with patch.object(cd, 'verify', return_value={'image': 'v1'}):
            snap = cd.snapshot('frontend', current, [
                {'op': 'add', 'path': '/spec/source/kustomize', 'value': {'patches': []}}])
            self.assertNotIn('kustomize', snap['source'])
            self.assertIn('kustomize', snap['target'])
            history['source'] = {}
            with self.assertRaises(RuntimeError):
                cd.snapshot('frontend', current, [])

    def test_runtime_digest_is_required(self):
        digest = 'sha256:' + 'a'*64
        pod = {'containers': [dict(name='worker', image='repo@'+digest)]}
        status = dict(observedGeneration=1, updatedReplicas=1, availableReplicas=1, readyReplicas=1)
        deploy = dict(metadata=dict(generation=1), status=status,
                      spec=dict(replicas=1, selector=dict(matchLabels={'app': 'demo'}), template=dict(spec=pod)))
        runtime = dict(name='worker', ready=True, imageID='repo@'+digest)
        pods = {'items': [dict(metadata={}, spec=pod, status=dict(containerStatuses=[runtime]))]}
        with patch.object(cd, 'get', side_effect=[deploy, pods, deploy, pods]):
            cd.inspect_deploy('demo', 'demo', 'repo@'+digest)
            runtime['imageID'] = 'repo@sha256:' + 'b'*64
            with self.assertRaises(RuntimeError):
                cd.inspect_deploy('demo', 'demo', 'repo@'+digest)

    def test_frontend_separate_images_and_init_completion(self):
        def image(repo, digit):
            return repo + '@sha256:' + digit * 64

        manifest_web = image('team/web', '1')
        candidate = image('team/web', '2')
        nginx = image('nginx', '3')
        envoy = image('envoyproxy/envoy', '4')
        spec = dict(initContainers=[dict(name='copy-static', image=candidate)],
                    containers=[dict(name='django', image=candidate), dict(name='nginx', image=nginx),
                                dict(name='envoy', image=envoy)])
        import copy
        manifest = copy.deepcopy(spec)
        manifest['initContainers'][0]['image'] = manifest_web
        manifest['containers'][0]['image'] = manifest_web
        statuses = [dict(name=c['name'], ready=True, imageID=c['image']) for c in spec['containers']]
        init_status = dict(name='copy-static', imageID=candidate, state={'terminated': {'exitCode': 0}})
        status = dict(observedGeneration=1, updatedReplicas=2, availableReplicas=2, readyReplicas=2)
        deploy = dict(metadata=dict(generation=1), status=status, spec=dict(
            replicas=2, selector=dict(matchLabels={'app': 'frontend'}), template=dict(spec=spec)))
        pods = {'items': [dict(metadata={'name': str(n)}, spec=spec, status=dict(
            containerStatuses=statuses, initContainerStatuses=[init_status])) for n in range(2)]}

        def inspect(*, desired=True):
            rendered = {c['name']: c['image'] for c in cd.containers(manifest)}
            for name in ('django', 'copy-static'):
                rendered[name] = candidate
            with patch.object(cd, 'get', side_effect=[deploy, pods]), patch.object(cd, 'kube', return_value='{}'):
                # Argo CD may retain the previous web override during a config-only update.
                return cd.inspect_deploy('frontend', 'frontend', None, desired=rendered if desired else None)[0]

        self.assertEqual(inspect()['envoy'], envoy)
        statuses[-1]['imageID'] = image('envoyproxy/envoy', '5')
        with self.assertRaisesRegex(RuntimeError, 'runtime digest mismatch'):
            inspect()
        statuses[-1]['imageID'] = envoy
        init_status['state']['terminated']['exitCode'] = 1
        with self.assertRaisesRegex(RuntimeError, 'init container did not complete'):
            inspect()
        init_status['state']['terminated']['exitCode'] = 0
        spec['containers'][-1]['image'] = statuses[-1]['imageID'] = image('envoyproxy/envoy', '5')
        with self.assertRaisesRegex(RuntimeError, 'unexpected rendered image: envoy'):
            inspect()
        self.assertEqual(inspect(desired=False)['envoy'], image('envoyproxy/envoy', '5'))
        spec['containers'].pop()
        statuses.pop()
        with self.assertRaisesRegex(RuntimeError, 'differs from rendered'):
            inspect()
        manifest['containers'].pop()
        self.assertNotIn('envoy', inspect())

    def test_partial_failure_reverse_order_and_failed_recovery(self):
        for fail in [False, True]:
            with self.subTest(fail=fail), patch.object(cd, 'admission'), patch.object(cd, 'swap') as swap:
                names = ['frontend', 'cart-worker']
                (self.root / 'journal').write_text('\n'.join(names))
                for name in names:
                    (self.root / (name + '.json')).write_text('{}')
                self.shell.side_effect = subprocess.CalledProcessError(1, 'deploy')
                with patch.object(cd, 'restore', side_effect=[RuntimeError('busy') if fail else None, None]) as restore:
                    with self.assertRaises(subprocess.CalledProcessError):
                        cd.apply('candidate', self.root, 'abc', batch(*names))
                    self.assertEqual([c.args[0] for c in restore.call_args_list], names[::-1])
                self.assertEqual(swap.call_count, 2)
                remaining = ('frontend',) if fail else ('cart', 'frontend', 'redis')
                swap.assert_called_with(remaining, self.root.name, '')
        self.assertIn('lock-retained', cd.REPORT.read_text())

    def test_success_and_early_refusal(self):
        self.shell.return_value.returncode = 0
        with patch.object(cd, 'swap') as swap, patch.object(cd, 'admission') as check:
            cd.apply('candidate', self.root, 'sha', batch('frontend'))
            self.assertEqual(swap.call_args.args, (('frontend',), self.root.name, ''))
            check.side_effect = RuntimeError('active')
            with self.assertRaises(RuntimeError):
                cd.apply('candidate', self.root, 'sha', batch('frontend'))
            self.assertEqual(self.shell.call_count, 1)

    def test_contention_and_admission_denial(self):
        scopes = ('frontend', 'pipeline')
        data = dict.fromkeys(release_lock.SLOTS, '')
        data.update(owner=release_lock.SCHEMA, frontend='mine', pipeline='mine', airflow='other')
        cm = {'metadata': {'uid': 'lock-id'}, 'data': data}
        with patch.object(cd, 'get', return_value=cm), patch.object(cd, 'kube') as kube, \
                patch.object(cd.policy_checks, 'check_lock_activity') as check:
            for requested, expected, new in ((scopes, '', 'mine'), (('airflow',), 'mine', '')):
                with self.assertRaises(RuntimeError):
                    cd.swap(requested, expected, new)
            kube.assert_not_called()
            cd.admission('mine', scopes)
            call, = kube.call_args_list
            self.assertEqual(call.kwargs['denied'], 'pipeline')
            self.assertIn('--dry-run=server', call.args)
            self.assertEqual(json.loads(call.kwargs['body'])['kind'], 'Job')
            check.assert_called_once_with(cd, scopes)
            kube.reset_mock()
            cd.admission('mine', ('frontend',))
            kube.assert_not_called()
        self.remote.assert_not_called()

    def test_restore_rechecks_version_and_health(self):
        rev = 'a' * 40
        record = dict(uid='uid', destination={}, source={'path': 'old'}, target={'path': 'new'},
                      revision=rev, state={'frontend': 'old'})
        app = dict(metadata=dict(uid='uid', resourceVersion='88'),
                   spec=dict(project='default', destination={}, source=record['target']),
                   status=dict(history=[dict(revision=rev)]))
        after = dict(spec=dict(source=record['source']), status=dict(health=dict(status='Healthy'),
                     operationState=dict(phase='Succeeded', syncResult=dict(revision=rev))))
        self.remote.side_effect = [json.dumps(app), '', '', '', json.dumps(after)]
        with patch.object(cd, 'admission'), patch.object(cd, 'verify') as check:
            cd.restore('frontend', record, 'owner', self.root, 'b' * 40)
            check.assert_called_once_with('frontend', {}, record['state'])
            self.assertIn(rev, self.remote.call_args_list[2].args)
            self.remote.side_effect = [json.dumps(dict(app, operation={'sync': {}}))]
            with self.assertRaises(RuntimeError):
                cd.restore('frontend', record, 'owner', self.root, 'b' * 40)
            with patch.object(cd.os, 'environ', {}), self.assertRaises(RuntimeError):
                cd.restore('delta', record, 'owner', self.root, 'b' * 40)

    def test_bad_http_and_fallback(self):
        with patch.object(probe, 'request', side_effect=['<html>Error</html>']), self.assertRaises(ValueError):
            probe.frontend()
        with patch.object(probe, 'request', side_effect=[
                '<a class="product-card-link" href="/store/products/5/">', 'css', '<html>5</html>']):
            self.assertTrue(probe.frontend()['detail'])
        models = [json.dumps({key + '_version': 'v1', 'bundle_sha256': 'a' * 64})
                  for key in ('rec_model', 'conversion_model')]
        with patch.object(probe, 'request', side_effect=models + ['{"status":"ok","is_fallback":true}']):
            with self.assertRaises(ValueError):
                probe.backend()
        with patch.object(probe, 'request', return_value='rec_conversion_request_lag_available{p="0"} 0\n'):
            with self.assertRaises(ValueError):
                probe.conversion()

    def test_template_and_image_drift(self):
        old = {'worker': 'old'}
        with patch.object(cd, 'inspect_app', return_value={'worker': 'new'}), self.assertRaises(RuntimeError):
            cd.verify('cart-worker', {}, old)
        with patch.object(cd, 'get', return_value={'data': {'image': 'tag', 'job.yaml':
                'spec: {template: {spec: {containers: []}}}'}}), self.assertRaises(RuntimeError):
            cd.inspect_app('replay', {})

    def test_replay_pins_run_and_rejects_substitution(self):
        launcher = module(release.K8S / 'replay/start.py')
        job = yaml.safe_load((release.K8S / 'replay/job.yaml').read_bytes())
        image = job['spec']['template']['spec']['containers'][0]['image']
        run = dict(RUN_ID='r1', ACTION_TOPIC='topic', DATA06_REPLAY_SPEED='10')
        data = {'job.yaml': yaml.safe_dump(job), 'image': image}
        new = launcher.prepare(data, run, 'r1')
        self.assertEqual(new['metadata']['annotations']['team5.io/run-id'], 'r1')
        with self.assertRaises(ValueError):
            launcher.prepare(data, run, 'r2')
        job['spec']['template']['spec']['containers'][0]['command'] = ['invalid']
        with self.assertRaises(ValueError):
            launcher.prepare(dict(data, **{'job.yaml': yaml.safe_dump(job)}), run, 'r1')

    def test_rollout_and_lock_manifests(self):
        for app in ('frontend', 'backend'):
            spec = yaml.safe_load((release.K8S / app / 'deployment.yaml').read_bytes())['spec']
            self.assertEqual(spec['strategy']['rollingUpdate'], {'maxUnavailable': 0, 'maxSurge': 1})
            pod = spec['template']['spec']
            self.assertGreaterEqual(spec['minReadySeconds'], 10)
            self.assertGreaterEqual(pod['terminationGracePeriodSeconds'], 60)
            containers = {container['name']: container for container in pod['containers']}
            for name, container in containers.items():
                self.assertIn('readinessProbe', container, f'{app}/{name}')
            drain_targets = ('nginx', 'django') if app == 'frontend' else ('fastapi',)
            for name in drain_targets:
                self.assertIn(name, containers, app)
                self.assertIn('preStop', containers[name].get('lifecycle', {}), f'{app}/{name}')
        cm, *objects = yaml.safe_load_all((CI / 'argocd/release-lock.yaml').read_bytes())
        self.assertEqual(cm['data'], dict.fromkeys(release_lock.SLOTS, '') | {'owner': release_lock.SCHEMA})
        self.assertEqual(len(objects), 6)
        names = set()
        for policy, binding in zip(objects[::2], objects[1::2]):
            self.assertEqual(cm['metadata']['name'], binding['spec']['paramRef']['name'])
            self.assertEqual(binding['spec']['policyName'], policy['metadata']['name'])
            self.assertEqual(binding['spec']['validationActions'], ['Deny'])
            validation, = policy['spec']['validations']
            scope = validation['message'].split('/')[-1]
            names.add(scope)
            self.assertIn(f"params.data['{scope}'] == ''", validation['expression'])
        self.assertEqual(names, set(release_lock.PROBES))
