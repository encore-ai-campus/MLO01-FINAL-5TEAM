"""No network. Synthetic application history, health, admission and rollback failures."""
import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import shutil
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


def replica_set(pod, count=1, uid='owner', name='rs'):
    owner = dict(controller=True, kind='Deployment', uid=uid)
    return dict(metadata=dict(name=name, ownerReferences=[owner]),
                spec=dict(replicas=count, template=dict(spec=pod)), status=dict(replicas=count))


class GeneratedConfigMaps(unittest.TestCase):
    @unittest.skipUnless(shutil.which('kubectl'), 'requires local kubectl kustomize')
    def test_generated_configmaps_resist_pruning(self):
        for app in ('frontend', 'backend', 'cloudflared', 'redis-consumer'):
            folder = release.K8S / app
            generated = yaml.safe_load((folder / 'kustomization.yaml').read_bytes())['configMapGenerator']
            # This test renders local files only. Never contact the API server.
            docs = list(yaml.safe_load_all(subprocess.check_output(['kubectl', 'kustomize', str(folder)])))
            for item in generated:
                cm, = [d for d in docs if d['kind'] == 'ConfigMap'
                       and d['metadata']['name'].startswith(item['name'] + '-')]
                annotations = cm['metadata']['annotations']
                self.assertEqual(annotations['argocd.argoproj.io/sync-options'], 'Prune=false')
                self.assertEqual(annotations['argocd.argoproj.io/compare-options'], 'IgnoreExtraneous')


class ConfigMapRetention(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(cd, 'REPORT', self.root / 'journal.jsonl'))
        self.enterContext(patch.object(cd, 'remote', side_effect=AssertionError('SSH disabled')))
        self.enterContext(patch.object(cd.time, 'sleep'))
        image = 'repo@sha256:' + 'a' * 64
        container = dict(name='worker', image=image, envFrom=[{'configMapRef': {'name': 'runtime'}}])
        self.spec = dict(containers=[container])
        self.dep = dict(metadata=dict(name='demo', uid='owner', generation=2),
                        spec=dict(replicas=1, selector=dict(matchLabels={'app': 'demo'}),
                                  template=dict(spec=self.spec)),
                        status=dict(observedGeneration=2, updatedReplicas=1, availableReplicas=1, readyReplicas=1))
        self.pods = [dict(metadata=dict(name='pod'), spec=self.spec, status=dict(
            phase='Running', conditions=[dict(type='Ready', status='True')],
            containerStatuses=[dict(name='worker', ready=True, imageID=image)]))]
        self.old = dict(containers=[dict(name='old', env=[dict(name='FLAG', valueFrom={
            'configMapKeyRef': {'name': 'old-runtime', 'key': 'flag'}})])])
        self.sets = [replica_set(self.spec), replica_set(self.old, count=0, name='old')]
        self.maps = {name: dict(kind='ConfigMap', metadata={'name': name}, data={'flag': 'private-fixture'})
                     for name in ('runtime', 'old-runtime')}
        self.enterContext(patch.object(cd, 'get', side_effect=self.get))
        self.query = self.enterContext(patch.object(cd, 'kube', side_effect=self.kube))

    def get(self, *args):
        if args == ('deployment', 'demo'):
            return self.dep
        kind, flag, selector = args
        self.assertEqual((flag, selector), ('-l', 'app=demo'))
        return dict(items={'pods': self.pods, 'replicasets': self.sets}[kind])

    def kube(self, *args):
        self.assertEqual(args[:2], ('get', 'configmap'))
        self.assertEqual(args[-3:], ('--ignore-not-found', '-o', 'json'))
        names = args[2:-3]
        self.assertTrue(names)
        maps = [self.maps[n] for n in names if n in self.maps]
        if len(names) == 1 and maps:
            return json.dumps(maps[0])
        return json.dumps(dict(kind='List', items=maps))

    def test_evicted_history_does_not_change_rollout_or_rollback_evidence(self):
        baseline = cd.verify('demo', {})
        self.pods.insert(0, dict(metadata={'name': 'old'}, spec=self.old,
                                 status=dict(phase='Failed', reason='Evicted')))
        self.assertEqual(cd.verify('demo', {}, baseline), baseline)
        self.pods.pop()
        with self.assertRaisesRegex(RuntimeError, 'pod count'):
            cd.inspect_deploy('demo', 'demo', None)

    def test_rollout_rejects_unready_or_non_running_pod_with_stale_container_status(self):
        status = self.pods[0]['status']
        for phase, ready in [('Pending', 'True'), ('Unknown', 'True'), ('Failed', 'True'),
                             ('Running', 'False')]:
            with self.subTest(phase=phase), self.assertRaisesRegex(RuntimeError, 'pod not ready'):
                status.update(phase=phase, conditions=[dict(type='Ready', status=ready)])
                cd.inspect_deploy('demo', 'demo', None)

    def test_rollback_matches_original_settings_not_history_count(self):
        state = cd.verify('demo', {})
        self.sets.append(replica_set(self.spec, 0, name='new-revision'))
        self.assertEqual(cd.verify('demo', {}, state), state)
        self.maps['runtime']['data']['flag'] = 'other-private-fixture'
        with self.assertRaisesRegex(RuntimeError, 'changed before promotion'):
            cd.configmap_guard.before_change(cd, 'demo', state)
        with self.assertRaisesRegex(RuntimeError, 'recovery differs'):
            cd.verify('demo', {}, state)
        self.assertNotIn('private-fixture', json.dumps(state) + cd.REPORT.read_text())

    def test_before_sync_blocks_before_journal_or_write(self):
        state = cd.verify('demo', {})
        (self.root / 'stream-plan').write_text(json.dumps(batch('frontend')))
        (self.root / 'frontend.json').write_text(json.dumps({'state': state}))
        self.maps['runtime']['metadata']['deletionTimestamp'] = 'now'
        with patch.object(cd, 'admission'), patch.object(cd.policy_checks, 'enforce'), \
                self.assertRaisesRegex(RuntimeError, 'changed before promotion'):
            cd.hook(self.root, 'start', 'frontend', self.root)
        self.assertFalse((self.root / 'journal').exists())

    def test_new_map_allowed_if_previous_version_is_still_recoverable(self):
        state = cd.verify('demo', {})
        self.maps['new'] = dict(kind='ConfigMap', metadata=dict(name='new'), data={'flag': 'changed'})
        ref = self.spec['containers'][0]['envFrom'][0]['configMapRef']
        ref['name'] = 'new'
        fresh = cd.verify('demo', {}, baseline=state)
        self.assertNotEqual(fresh['configmaps']['demo']['current'], state['configmaps']['demo']['current'])
        with self.assertRaisesRegex(RuntimeError, 'recovery differs'):
            cd.verify('demo', {}, state)
        ref['name'] = 'runtime'
        self.assertEqual(cd.verify('demo', {}, state), state)

    def test_lost_zero_replica_dependency_blocks_even_after_history_rotation(self):
        state = cd.verify('demo', {})
        self.maps.pop('old-runtime')
        self.sets.pop()
        with self.assertRaisesRegex(RuntimeError, 'changed before promotion'):
            cd.configmap_guard.before_change(cd, 'demo', state)
        with self.assertRaisesRegex(RuntimeError, 'old-runtime'):
            cd.verify('demo', {}, baseline=state)
        with self.assertRaisesRegex(RuntimeError, 'old-runtime'):
            cd.verify('demo', {}, state)

    def test_preexisting_stale_history_and_foreign_owners(self):
        self.maps.pop('old-runtime')
        cd.verify('demo', {})
        self.assertIn('"unavailableHistory": ["old-runtime"]', cd.REPORT.read_text())
        self.sets[-1]['status']['replicas'] = 1
        with self.assertRaisesRegex(RuntimeError, 'old-runtime'):
            cd.verify('demo', {})
        self.sets[-1] = replica_set(self.old, uid='other')
        cd.verify('demo', {})
        self.assertNotIn('old-runtime', self.query.call_args.args)
        self.sets.pop(0)
        with self.assertRaisesRegex(RuntimeError, 'no owned ReplicaSet'):
            cd.verify('demo', {})

    def test_terminating_pod_init_and_projected_volume_are_protected(self):
        old = dict(containers=[dict(name='old')], initContainers=self.old['containers'],
                   volumes=[dict(name='cfg', projected={'sources': [dict(
                       configMap=dict(name='settings', items=[dict(key='required', path='mounted')]))]})])
        self.pods.append(dict(metadata=dict(name='ending', deletionTimestamp='now'),
                              spec=old, status=dict(phase='Running')))
        self.maps['old-runtime']['data'].clear()
        with self.assertRaisesRegex(RuntimeError, 'old-runtime, settings'):
            cd.verify('demo', {})
        self.maps['old-runtime']['data']['flag'] = 'new'
        self.maps['settings'] = dict(kind='ConfigMap', metadata={'name': 'settings'},
                                     binaryData={'required': 'AQ=='})
        cd.verify('demo', {})
        self.maps['settings']['metadata']['deletionTimestamp'] = 'now'
        with self.assertRaisesRegex(RuntimeError, 'settings'):
            cd.verify('demo', {})

    def test_optional_missing_key_and_secret_are_not_required(self):
        self.spec['containers'][0]['env'] = [
            dict(name='OPT', valueFrom={'configMapKeyRef': dict(name='maybe', key='optional', optional=True)}),
            dict(name='PRIVATE', valueFrom={'secretKeyRef': dict(name='secret-name', key='private')})]
        self.spec['volumes'] = [dict(name='volume', configMap=dict(name='runtime',
                                items=[dict(key='flag', path='file')]))]
        cd.verify('demo', {})
        self.assertNotIn('secret-name', self.query.call_args.args)
        self.maps['runtime']['data'].clear()
        with self.assertRaisesRegex(RuntimeError, 'runtime'):
            cd.verify('demo', {})

    def test_unavailable_inventory_or_disappearing_live_map_blocks(self):
        self.maps.pop('runtime')
        with self.assertRaisesRegex(RuntimeError, 'runtime'):
            cd.verify('demo', {})
        self.query.side_effect = PermissionError('denied')
        with self.assertRaises(PermissionError):
            cd.verify('demo', {})


class BackendProbe(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(probe.Path, 'is_file', return_value=False))
        self.http = self.enterContext(patch.object(probe, 'request'))
        self.models = [{'rec_model_version': 'rec-v1', 'bundle_sha256': 'a' * 64},
                       {'conversion_model_version': 'cv-v1', 'bundle_sha256': 'b' * 64}]
        self.home = dict(status='fallback', is_fallback=True, fallback_reason='no_session',
                         rec_model_version='pop-20191201T000000Z-r1', recommendations=['12', '23'])
        self.detail = dict(status='ok', is_fallback=False, ranking_mode='item_neighbors',
                           rec_model_version='rec-v1', recommendations=['34'])

    def responses(self, *pages):
        self.http.reset_mock()
        self.http.side_effect = [json.dumps(item) for item in [*self.models, *pages]]

    def test_new_session_then_real_model_on_detail(self):
        self.responses(self.home, self.detail)
        result = probe.backend()
        self.assertEqual(result, dict(rec_model=['rec-v1', 'a' * 64],
                                      conversion_model=['cv-v1', 'b' * 64], prediction='ci-only'))
        self.assertEqual([call.args[1] for call in self.http.call_args_list], [
            '/internal/model-version/rec_model', '/internal/model-version/conversion_model',
            '/internal/recommendations', '/internal/recommendations/detail'])
        self.assertTrue(all(call.args[3] is True for call in self.http.call_args_list))
        home, detail = [call.args[2] for call in self.http.call_args_list[-2:]]
        self.assertEqual((home['page'], detail['page'], detail['current_product_id']), ('home', 'detail', 12))
        self.assertEqual(home['raw_session_id'], detail['raw_session_id'])
        self.assertEqual(home['replay_status'], 'no_replay')
        self.assertNotIn('user_id', home)

    def test_home_outages_and_inconsistent_fallback_do_not_reach_detail(self):
        for update in [dict(fallback_reason='bundle_unavailable'), dict(fallback_reason='redis_timeout'),
                       dict(fallback_reason='ranking_unavailable'), dict(is_fallback=False),
                       dict(status='ok'), dict(fallback_reason=None), dict(rec_model_version='rec-v1')]:
            with self.subTest(update=update):
                self.responses(dict(self.home, **update), self.detail)
                with self.assertRaises(ValueError):
                    probe.backend()
                self.assertEqual(self.http.call_count, 3)

    def test_bad_products_never_pass(self):
        for products in ([], '123', [True], ['0'], [2**63], ['bad'], ['12', '12']):
            with self.subTest(products=products):
                self.responses(dict(self.home, recommendations=products), self.detail)
                with self.assertRaises(ValueError):
                    probe.backend()
                self.responses(self.home, dict(self.detail, recommendations=products))
                with self.assertRaises(ValueError):
                    probe.backend()

    def test_detail_requires_neighbors_and_matching_model(self):
        for update in [dict(status='unavailable'), dict(is_fallback=True), dict(rec_model_version='old'),
                       dict(ranking_mode='fallback'), dict(recommendations=['12']),
                       dict(status='fallback', is_fallback=True, fallback_reason='redis_timeout')]:
            with self.subTest(update=update):
                self.responses(self.home, dict(self.detail, **update), self.detail)
                with self.assertRaises(ValueError):
                    probe.backend()
                self.assertEqual(self.http.call_count, 4)

    def test_only_no_neighbors_allows_next_home_product(self):
        missing = dict(self.home, fallback_reason='detail_no_neighbors')
        self.responses(self.home, missing, self.detail)
        probe.backend()
        self.assertEqual([c.args[2]['current_product_id'] for c in self.http.call_args_list[3:]], [12, 23])
        self.responses(self.home, missing, missing)
        with self.assertRaises(ValueError):
            probe.backend()
        self.assertEqual(self.http.call_count, 5)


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
        deploy = dict(metadata=dict(generation=1, name='demo', uid='owner'), status=status,
                      spec=dict(replicas=1, selector=dict(matchLabels={'app': 'demo'}), template=dict(spec=pod)))
        runtime = dict(name='worker', ready=True, imageID='repo@'+digest)
        pods = {'items': [dict(metadata={}, spec=pod, status=dict(
            phase='Running', conditions=[dict(type='Ready', status='True')], containerStatuses=[runtime]))]}
        with patch.object(cd, 'get', side_effect=[deploy, pods, dict(items=[replica_set(pod)])] * 2):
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
        deploy = dict(metadata=dict(generation=1, name='frontend', uid='owner'), status=status,
                      spec=dict(replicas=2, selector=dict(matchLabels={'app': 'frontend'}),
                                template=dict(spec=spec)))
        pods = {'items': [dict(metadata={'name': str(n)}, spec=spec, status=dict(
            phase='Running', conditions=[dict(type='Ready', status='True')],
            containerStatuses=statuses, initContainerStatuses=[init_status])) for n in range(2)]}

        def inspect(*, desired=True):
            rendered = {c['name']: c['image'] for c in cd.containers(manifest)}
            for name in ('django', 'copy-static'):
                rendered[name] = candidate
            rows = [deploy, pods, dict(items=[replica_set(spec)])]
            with patch.object(cd, 'get', side_effect=rows), patch.object(cd, 'kube', return_value='{}'):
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

    def test_payment_proof_required_for_replacement(self):
        for name in ('frontend', 'cart-worker'):
            for refs, result, valid in (({}, 'legacy-verified', True), ({name: 'new'}, 'legacy-verified', False),
                                        ({name: 'new'}, 'verified', True), ({}, None, False)):
                self.check_payment_proof(name, refs, result, valid)

    def check_payment_proof(self, name, refs, result, valid):
        facts = [{'payment_schema': result}]
        with patch.object(cd, 'inspect_deploy', return_value=({}, facts, {})), patch.object(cd, 'audit'):
            if valid:
                cd.inspect_app(name, refs)
            else:
                with self.assertRaisesRegex(RuntimeError, 'payment schema'):
                    cd.inspect_app(name, refs)

    def test_payment_before_first_web_rollout(self):
        from unittest.mock import MagicMock
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        valid = (True, True, True)
        for row in ((False, True, True), (True, False, False), (True, True, False)):
            cursor.fetchone.side_effect = [row]
            with self.assertRaisesRegex(ValueError, 'payment-writer'):
                probe.legacy_payment_schema(connection)
        cursor.fetchone.side_effect = [valid, (True, False, True)]
        with self.assertRaisesRegex(ValueError, 'payment-grants'):
            probe.legacy_payment_schema(connection)
        cursor.fetchone.side_effect = [valid, valid]
        probe.legacy_payment_schema(connection)
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in cursor.execute.call_args_list))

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
